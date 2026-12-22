"""V5-3 database-backed durable task queue and worker."""

from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable

from app.domain.ids import iso_now, utc_now
from app.infrastructure.providers.base import ProviderFailure
from app.infrastructure.tasks.task_engine import (
    TERMINAL_TASK_STATES,
    TaskEngine,
    TaskRepository,
    TaskState,
)
from app.core.observability.logging import set_trace_id


CANCELABLE_TASK_STATES = ("pending", "queued", "running", "polling")
JobHandler = Callable[[dict[str, Any], dict[str, Any]], Any]


def _iso_after_ms(milliseconds: int) -> str:
    value = max(0, int(milliseconds))
    return (utc_now() + timedelta(milliseconds=value)).isoformat(
        timespec="milliseconds"
    )


@dataclass(frozen=True)
class DurableJob:
    task_id: str
    job_type: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_owner: str


class DurableQueueTaskEngine(TaskEngine):
    """A database-backed lease queue with resumable, multi-process workers.

    The default synchronous engine and the legacy in-process ``queue`` engine
    remain available. This class is selected explicitly with
    ``MEMORY_GATEWAY_TASK_ENGINE=durable``. Jobs are represented by rows in
    ``task_queue_job`` (migration 012) and contain a job type plus a serializable
    payload; executable callbacks are registered by job type, never persisted.
    """

    mode = "durable"
    durable = True

    def __init__(
        self,
        task_repository: TaskRepository,
        db: Any | None = None,
        *,
        workers: int = 1,
        max_retries: int = 1,
        retry_backoff_ms: int = 500,
        task_timeout_ms: int = 60_000,
        lease_seconds: int = 120,
        poll_interval_ms: int = 200,
        audit: Any | None = None,
        auto_start: bool = True,
    ) -> None:
        self.tasks = task_repository
        self.db = db if db is not None else getattr(task_repository, "db", None)
        if self.db is None:
            raise ValueError("DurableQueueTaskEngine requires a database")
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_ms = max(0, int(retry_backoff_ms))
        self.task_timeout_ms = max(0, int(task_timeout_ms))
        self.lease_seconds = max(1, int(lease_seconds))
        self.poll_interval = max(0.01, int(poll_interval_ms) / 1000.0)
        self.audit = audit
        self.auto_start = bool(auto_start)
        self._handlers: dict[str, JobHandler] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._workers: list[threading.Thread] = []
        self._worker_count = max(1, int(workers))
        self._worker_id = f"durable-{uuid.uuid4().hex[:8]}"
        if self.auto_start:
            self.start()

    # ------------------------------------------------------------------
    # Public engine API
    # ------------------------------------------------------------------
    @property
    def started(self) -> bool:
        return any(thread.is_alive() for thread in self._workers)

    def register_handler(self, job_type: str, handler: JobHandler) -> None:
        if not callable(handler):
            raise TypeError("job handler must be callable")
        self._handlers[str(job_type)] = handler

    def wake(self, task_id: str | None = None) -> None:
        self._wake.set()

    def submit(self, task_id: str, run: Callable[[], Any]) -> Any:
        """Durable jobs cannot be represented by in-process closures."""
        raise RuntimeError(
            "DurableQueueTaskEngine does not accept in-process callables; "
            "use enqueue(task_id, job_type, payload) and register_handler()."
        )

    def enqueue(
        self,
        task_id: str,
        job_type: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if not task:
            raise ValueError(f"task not found: {task_id}")
        if str(task.get("status") or "") in TERMINAL_TASK_STATES:
            raise RuntimeError("cannot enqueue a terminal task")
        now = iso_now()
        existing = self.db.fetchone(
            "SELECT state FROM task_queue_job WHERE task_id = ?", (task_id,)
        )
        if existing is None:
            self.db.execute(
                "INSERT OR IGNORE INTO task_queue_job "
                "(task_id, job_type, payload_json, state, attempts, max_attempts, "
                " available_at, lease_owner, lease_expires_at, last_error, "
                " created_at, updated_at) "
                "VALUES (?, ?, ?, 'queued', 0, ?, ?, NULL, NULL, NULL, ?, ?)",
                (
                    task_id,
                    str(job_type),
                    json.dumps(payload or {}, ensure_ascii=False, default=str),
                    self.max_retries + 1,
                    now,
                    now,
                    now,
                ),
            )
            updated = self.db.fetchone(
                "UPDATE task_run SET status = ? WHERE id = ? "
                "AND status IN ('pending', 'queued', 'running') RETURNING id",
                (TaskState.QUEUED.value, task_id),
            )
            if updated is None:
                # A cancel/finish won the race before this enqueue became visible.
                self.db.execute(
                    "UPDATE task_queue_job SET state = 'canceled', updated_at = ? "
                    "WHERE task_id = ? AND state = 'queued'",
                    (now, task_id),
                )
                return {
                    "task_id": task_id,
                    "status": str((self.tasks.get(task_id) or {}).get("status") or "queued"),
                    "accepted": False,
                    "execution_mode": self.mode,
                }
            self.tasks.update(
                task_id,
                output={"accepted": True, "execution_mode": self.mode},
            )
            self._audit(task_id, "task.queued", {"execution_mode": self.mode})
        if self.auto_start:
            self.start()
        self._wake.set()
        return {
            "task_id": task_id,
            "status": TaskState.QUEUED.value,
            "accepted": True,
            "execution_mode": self.mode,
        }

    def get_job(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM task_queue_job WHERE task_id = ?", (task_id,)
        )
        if not row:
            return None
        result = dict(row)
        try:
            result["payload"] = json.loads(result.get("payload_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            result["payload"] = {}
        return result

    def start(self) -> None:
        if self.started:
            return
        self._stop.clear()
        for index in range(self._worker_count):
            thread = threading.Thread(
                target=self._worker_loop,
                name=f"heart-durable-worker-{self._worker_id}-{index}",
                daemon=True,
            )
            thread.start()
            self._workers.append(thread)

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in list(self._workers):
            thread.join(timeout=timeout)
        self._workers.clear()

    def run_forever(self) -> None:
        self.start()
        try:
            while not self._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            self.stop()

    def wait_for_task(self, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            task = self.tasks.get(task_id)
            if task and str(task.get("status") or "") in TERMINAL_TASK_STATES:
                return task
            if time.monotonic() >= deadline:
                return task or {}
            time.sleep(0.02)

    def mark_polling(self, task_id: str) -> None:
        self.tasks.update(task_id, status=TaskState.POLLING.value)
        self._audit(task_id, "task.polling", {"execution_mode": self.mode})

    def cancel(self, task_id: str) -> dict[str, Any]:
        return self.cancel_task(task_id).get("task") or {}

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if not task:
            return {"task": {}, "applied": False}
        if str(task.get("status") or "") in TERMINAL_TASK_STATES:
            return {"task": task, "applied": False}
        previous_status = task.get("status")
        output = {
            "canceled": True,
            "execution_mode": self.mode,
            "previous_status": previous_status,
        }
        updated = self.db.fetchone(
            "UPDATE task_run SET status = ?, output_json = ?, finished_at = ? "
            "WHERE id = ? AND status IN ('pending', 'queued', 'running', 'polling') "
            "RETURNING id",
            (
                TaskState.CANCELED.value,
                json.dumps(output, ensure_ascii=False, default=str),
                iso_now(),
                task_id,
            ),
        )
        if updated is None:
            return {"task": self.tasks.get(task_id) or task, "applied": False}
        self.db.execute(
            "UPDATE task_queue_job SET state = 'canceled', lease_owner = NULL, "
            "lease_expires_at = NULL, updated_at = ? "
            "WHERE task_id = ? AND state IN ('queued', 'leased')",
            (iso_now(), task_id),
        )
        self._audit(
            task_id,
            "task.canceled",
            {"previous_status": previous_status, "execution_mode": self.mode},
        )
        return {"task": self.tasks.get(task_id) or {}, "applied": True}

    # ------------------------------------------------------------------
    # Worker loop and claim
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._claim_next()
            except Exception:
                job = None
            if job is None:
                self._wake.wait(self.poll_interval)
                self._wake.clear()
                continue
            try:
                self._process_job(job)
            except Exception:
                # Claims are persisted; further recovery happens through
                # lease expiry even if a single worker thread errors.
                continue

    def _claim_next(self) -> DurableJob | None:
        now = iso_now()
        candidates = self.db.fetchall(
            "SELECT task_id FROM task_queue_job "
            "WHERE (state = ? AND (available_at IS NULL OR available_at <= ?)) "
            "OR (state = ? AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?) "
            "ORDER BY created_at, task_id LIMIT 25",
            ("queued", now, "leased", now),
        )
        for candidate in candidates:
            task_id = str(candidate["task_id"])
            token = f"{self._worker_id}:{uuid.uuid4().hex}"
            leased_until = _iso_after_ms(self.lease_seconds * 1000)
            claimed = self.db.fetchone(
                "UPDATE task_queue_job SET state = 'leased', lease_owner = ?, "
                "lease_expires_at = ?, attempts = attempts + 1, available_at = NULL, "
                "updated_at = ? "
                "WHERE task_id = ? AND "
                "((state = 'queued' AND (available_at IS NULL OR available_at <= ?)) "
                " OR (state = 'leased' AND lease_expires_at IS NOT NULL "
                " AND lease_expires_at <= ?)) RETURNING *",
                (token, leased_until, now, task_id, now, now),
            )
            if claimed is None:
                continue
            attempts = int(claimed.get("attempts") or 0)
            max_attempts = int(claimed.get("max_attempts") or 1)
            if attempts > max_attempts:
                self._expire_exhausted(claimed)
                continue
            try:
                payload = json.loads(claimed.get("payload_json") or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                payload = {}
            return DurableJob(
                task_id=task_id,
                job_type=str(claimed.get("job_type") or ""),
                payload=payload if isinstance(payload, dict) else {},
                attempts=attempts,
                max_attempts=max_attempts,
                lease_owner=token,
            )
        return None

    def _expire_exhausted(self, row: dict[str, Any]) -> None:
        task_id = str(row["task_id"])
        token = str(row.get("lease_owner") or "")
        now = iso_now()
        error = "worker lease expired after max attempts"
        self.db.execute(
            "UPDATE task_queue_job SET state = 'failed', lease_owner = NULL, "
            "lease_expires_at = NULL, last_error = ?, updated_at = ? "
            "WHERE task_id = ? AND state = 'leased' AND lease_owner = ?",
            (error, now, task_id, token),
        )
        output = {
            "status": TaskState.FAILED.value,
            "failure_detail": {
                "code": "worker_lease_expired",
                "message": error,
                "failure_modes": ["worker_lease_expired"],
            },
        }
        finished = self.db.fetchone(
            "UPDATE task_run SET status = ?, error = ?, output_json = ?, finished_at = ? "
            "WHERE id = ? AND status IN ('pending', 'queued', 'running', 'polling') "
            "RETURNING id",
            (
                TaskState.FAILED.value,
                error,
                json.dumps(output, ensure_ascii=False, default=str),
                now,
                task_id,
            ),
        )
        if finished is not None:
            self._audit(
                task_id,
                "task.lease_expired",
                {
                    "attempts": int(row.get("attempts") or 0),
                    "max_attempts": int(row.get("max_attempts") or 1),
                    "execution_mode": self.mode,
                },
            )
            self._audit(
                task_id,
                "task.failed",
                {"error_type": "worker_lease_expired", "execution_mode": self.mode},
            )

    def _prepare_job(self, job: DurableJob) -> dict[str, Any] | None:
        task = self.tasks.get(job.task_id)
        if task is None:
            self._mark_job_terminal(job, "failed", "task missing")
            return None
        status = str(task.get("status") or "")
        if status == TaskState.CANCELED.value:
            self._mark_job_terminal(job, "canceled")
            return None
        if status in TERMINAL_TASK_STATES:
            self._mark_job_terminal(job, "completed")
            return None
        if status in {"pending", "queued"}:
            updated = self.db.fetchone(
                "UPDATE task_run SET status = ?, started_at = ? WHERE id = ? "
                "AND status IN ('pending', 'queued') RETURNING id",
                (TaskState.RUNNING.value, iso_now(), job.task_id),
            )
            if updated is None:
                current = self.tasks.get(job.task_id)
                if current and current.get("status") == TaskState.CANCELED.value:
                    self._mark_job_terminal(job, "canceled")
                return None
            task = self.tasks.get(job.task_id) or task
        if str(task.get("status") or "") not in {"running", "polling"}:
            return None
        set_trace_id(str(task.get("trace_id") or job.task_id))
        self._audit(
            job.task_id,
            "task.running",
            {"attempt": job.attempts, "execution_mode": self.mode},
        )
        return task

    def _process_job(self, job: DurableJob) -> None:
        task = self._prepare_job(job)
        if task is None:
            return
        handler = self._handlers.get(job.job_type)
        if handler is None:
            self._handle_exception(
                job,
                RuntimeError(f"no durable task handler registered for {job.job_type}"),
            )
            return
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop,
            args=(job, heartbeat_stop),
            name=f"{self._worker_id}-heartbeat",
            daemon=True,
        )
        heartbeat.start()
        try:
            result = self._run_with_timeout(lambda: handler(task, dict(job.payload)))
        except FutureTimeoutError:
            self._handle_timeout(job)
        except Exception as exc:
            self._handle_exception(job, exc)
        else:
            self._handle_success(job, result)
        finally:
            heartbeat_stop.set()
            heartbeat.join(timeout=1.0)

    def _heartbeat_loop(self, job: DurableJob, stop_event: threading.Event) -> None:
        interval = max(0.2, float(self.lease_seconds) / 3.0)
        while not stop_event.wait(interval):
            try:
                now = iso_now()
                self.db.execute(
                    "UPDATE task_queue_job SET lease_expires_at = ?, updated_at = ? "
                    "WHERE task_id = ? AND state = 'leased' AND lease_owner = ?",
                    (
                        _iso_after_ms(self.lease_seconds * 1000),
                        now,
                        job.task_id,
                        job.lease_owner,
                    ),
                )
            except Exception:
                return

    # ------------------------------------------------------------------
    # Finalization helpers
    # ------------------------------------------------------------------
    def _mark_job_terminal(
        self, job: DurableJob, state: str, last_error: str | None = None
    ) -> None:
        self.db.execute(
            "UPDATE task_queue_job SET state = ?, lease_owner = NULL, "
            "lease_expires_at = NULL, last_error = COALESCE(?, last_error), "
            "updated_at = ? WHERE task_id = ? AND state = 'leased' "
            "AND lease_owner = ?",
            (state, last_error, iso_now(), job.task_id, job.lease_owner),
        )

    def _audit_discard(self, job: DurableJob) -> None:
        self._audit(
            job.task_id,
            "task.canceled_result_discarded",
            {"attempt": job.attempts, "execution_mode": self.mode},
        )

    def _handle_success(self, job: DurableJob, result: Any) -> None:
        status = self._status_from_result(result)
        output = result if isinstance(result, dict) else {"result": result}
        if status == TaskState.POLLING.value:
            self._handle_polling(job, output)
            return
        finished = self.db.fetchone(
            "UPDATE task_run SET status = ?, output_json = ?, error = NULL, finished_at = ? "
            "WHERE id = ? AND status IN ('running', 'polling') RETURNING id",
            (
                status,
                json.dumps(output, ensure_ascii=False, default=str),
                iso_now(),
                job.task_id,
            ),
        )
        if finished is not None:
            self._mark_job_terminal(job, "completed")
            self._audit(
                job.task_id,
                "task.finished",
                {"status": status, "execution_mode": self.mode},
            )
        else:
            self._audit_discard(job)

    def _handle_polling(self, job: DurableJob, output: dict[str, Any]) -> None:
        now = iso_now()
        finished = self.db.fetchone(
            "UPDATE task_run SET status = ?, output_json = ?, error = NULL, finished_at = NULL "
            "WHERE id = ? AND status IN ('running', 'polling') RETURNING id",
            (
                TaskState.POLLING.value,
                json.dumps(output, ensure_ascii=False, default=str),
                job.task_id,
            ),
        )
        if finished is None:
            self._audit_discard(job)
            return
        self.db.execute(
            "UPDATE task_queue_job SET state = 'polling', lease_owner = NULL, "
            "lease_expires_at = NULL, available_at = NULL, last_error = NULL, "
            "updated_at = ? WHERE task_id = ? AND state = 'leased' "
            "AND lease_owner = ?",
            (now, job.task_id, job.lease_owner),
        )
        self._audit(job.task_id, "task.polling", {"execution_mode": self.mode})

    def _handle_timeout(self, job: DurableJob) -> None:
        error = f"task exceeded {self.task_timeout_ms} ms"
        output = {"status": TaskState.TIMEOUT.value, "error": error}
        finished = self.db.fetchone(
            "UPDATE task_run SET status = ?, error = ?, output_json = ?, finished_at = ? "
            "WHERE id = ? AND status IN ('running', 'polling') RETURNING id",
            (
                TaskState.TIMEOUT.value,
                error,
                json.dumps(output, ensure_ascii=False, default=str),
                iso_now(),
                job.task_id,
            ),
        )
        if finished is not None:
            self._mark_job_terminal(job, "failed", error)
            self._audit(
                job.task_id,
                "task.timeout",
                {"timeout_ms": self.task_timeout_ms, "execution_mode": self.mode},
            )
        else:
            self._audit_discard(job)

    def _handle_exception(self, job: DurableJob, exc: Exception) -> None:
        failure_payload = (
            exc.to_dict()
            if isinstance(exc, ProviderFailure)
            else {
                "code": "task_worker_error",
                "message": f"{type(exc).__name__}: {exc}",
                "failure_modes": ["task_worker_error"],
                "retry_action": "retry_with_backoff",
            }
        )
        error = f"{type(exc).__name__}: {exc}"
        if job.attempts < job.max_attempts:
            queued_output = {
                "status": TaskState.QUEUED.value,
                "failure_detail": failure_payload,
            }
            retried = self.db.fetchone(
                "UPDATE task_run SET status = ?, error = ?, output_json = ?, "
                "finished_at = NULL WHERE id = ? AND status IN ('running', 'polling') "
                "RETURNING id",
                (
                    TaskState.QUEUED.value,
                    error,
                    json.dumps(queued_output, ensure_ascii=False, default=str),
                    job.task_id,
                ),
            )
            if retried is None:
                self._audit_discard(job)
                return
            requeued = self.db.fetchone(
                "UPDATE task_queue_job SET state = 'queued', available_at = ?, "
                "lease_owner = NULL, lease_expires_at = NULL, last_error = ?, "
                "updated_at = ? WHERE task_id = ? AND state = 'leased' "
                "AND lease_owner = ? RETURNING task_id",
                (
                    _iso_after_ms(self.retry_backoff_ms),
                    error,
                    iso_now(),
                    job.task_id,
                    job.lease_owner,
                ),
            )
            if requeued is not None:
                self._audit(
                    job.task_id,
                    "task.retry",
                    {
                        "attempt": job.attempts,
                        "error_type": type(exc).__name__,
                        "backoff_ms": self.retry_backoff_ms,
                        "execution_mode": self.mode,
                    },
                )
            else:
                self._audit_discard(job)
            return
        failure_output = {
            "status": TaskState.FAILED.value,
            "failure_detail": failure_payload,
        }
        finished = self.db.fetchone(
            "UPDATE task_run SET status = ?, error = ?, output_json = ?, "
            "finished_at = ? WHERE id = ? AND status IN ('running', 'polling') "
            "RETURNING id",
            (
                TaskState.FAILED.value,
                error,
                json.dumps(failure_output, ensure_ascii=False, default=str),
                iso_now(),
                job.task_id,
            ),
        )
        if finished is not None:
            self._mark_job_terminal(job, "failed", error)
            self._audit(
                job.task_id,
                "task.failed",
                {"error_type": type(exc).__name__, "execution_mode": self.mode},
            )
        else:
            self._audit_discard(job)

    def _run_with_timeout(self, run: Callable[[], Any]) -> Any:
        if self.task_timeout_ms <= 0:
            return run()
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(run)
            return future.result(timeout=self.task_timeout_ms / 1000.0)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _status_from_result(result: Any) -> str:
        if not isinstance(result, dict):
            return TaskState.SUCCESS.value
        value = str(result.get("status") or "").casefold()
        if value == "polling":
            return TaskState.POLLING.value
        if value in {"failed", "failed_quality_gate", "error"}:
            return TaskState.FAILED.value
        if value in {"partial", "succeeded_with_suspect", "suspect"}:
            return TaskState.PARTIAL.value
        return TaskState.SUCCESS.value

    def _audit(self, task_id: str, action: str, detail: dict[str, Any]) -> None:
        if self.audit is None:
            return
        task = self.tasks.get(task_id)
        if not task:
            return
        try:
            self.audit.log(
                action,
                tenant_id=task.get("tenant_id") or "unknown",
                user_id=task.get("user_id") or "unknown",
                trace_id=task.get("trace_id") or task_id,
                resource_type="task",
                resource_id=task_id,
                detail=detail,
            )
        except Exception:
            pass


__all__ = ["DurableJob", "DurableQueueTaskEngine"]
