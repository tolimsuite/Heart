from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Any, Callable

from app.observability.audit import AuditService
from app.infrastructure.providers.base import ProviderFailure
from app.infrastructure.tasks.task_engine import (
    TERMINAL_TASK_STATES,
    TaskEngine,
    TaskRepository,
    TaskState,
)


@dataclass
class QueuedJob:
    task_id: str
    run: Callable[[], Any]
    attempt: int = 1


class QueueTaskEngine(TaskEngine):
    """In-process queue/worker fallback for V2-1.

    No external broker is required. The engine persists task states through
    TaskRepository; a future Celery/RQ/Temporal adapter can replace this class
    without changing the TaskEngine.submit caller contract.
    """

    mode = "queue"

    def __init__(
        self,
        task_repository: TaskRepository,
        *,
        workers: int = 1,
        max_retries: int = 1,
        retry_backoff_ms: int = 500,
        task_timeout_ms: int = 60_000,
        audit: AuditService | None = None,
        auto_start: bool = True,
    ) -> None:
        self.tasks = task_repository
        self.max_retries = max(0, int(max_retries))
        self.retry_backoff_ms = max(0, int(retry_backoff_ms))
        self.task_timeout_ms = max(0, int(task_timeout_ms))
        self.audit = audit
        self._queue: queue.Queue[QueuedJob | None] = queue.Queue()
        self._stop = threading.Event()
        self._canceled: set[str] = set()
        self._state_lock = threading.RLock()
        self._workers: list[threading.Thread] = []
        self._worker_count = max(1, int(workers))
        if auto_start:
            self.start()

    @property
    def started(self) -> bool:
        return any(thread.is_alive() for thread in self._workers)

    def start(self) -> None:
        if self.started:
            return
        self._stop.clear()
        for index in range(self._worker_count):
            thread = threading.Thread(
                target=self._worker_loop,
                name=f"memory-gateway-worker-{index}",
                daemon=True,
            )
            thread.start()
            self._workers.append(thread)

    def submit(self, task_id: str, run: Callable[[], Any]) -> dict[str, Any]:
        with self._state_lock:
            self._canceled.discard(task_id)
            self.tasks.update(
                task_id,
                status=TaskState.QUEUED.value,
                output={"accepted": True, "execution_mode": self.mode},
            )
        self._queue.put(QueuedJob(task_id=task_id, run=run))
        self._audit(task_id, "task.queued", {"execution_mode": self.mode})
        self.start()
        return {
            "task_id": task_id,
            "status": TaskState.QUEUED.value,
            "accepted": True,
            "execution_mode": self.mode,
        }

    def mark_polling(self, task_id: str) -> None:
        with self._state_lock:
            self.tasks.update(task_id, status=TaskState.POLLING.value)
        self._audit(task_id, "task.polling", {})

    def cancel(self, task_id: str) -> dict[str, Any]:
        return self.cancel_task(task_id).get("task") or {}

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        """Cancel a non-terminal task and report whether this call changed it.

        Terminal tasks (including an already canceled one) are returned untouched,
        so a concurrent or repeated cancel never overwrites a finished result.
        """

        with self._state_lock:
            task = self.tasks.get(task_id)
            if not task:
                return {"task": {}, "applied": False}
            if task.get("status") in TERMINAL_TASK_STATES:
                return {"task": task, "applied": False}
            previous_status = task.get("status")
            self._canceled.add(task_id)
            self.tasks.update(
                task_id,
                status=TaskState.CANCELED.value,
                output={
                    "canceled": True,
                    "execution_mode": self.mode,
                    "previous_status": previous_status,
                },
                finished=True,
            )
            self._audit(
                task_id,
                "task.canceled",
                {
                    "previous_status": previous_status,
                    "execution_mode": self.mode,
                },
            )
            return {"task": self.tasks.get(task_id) or {}, "applied": True}

    def wait_for_task(self, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            task = self.tasks.get(task_id)
            if task and task.get("status") in TERMINAL_TASK_STATES:
                return task
            if time.monotonic() >= deadline:
                return task or {}
            time.sleep(0.02)

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = self._queue.get()
            if job is None:
                return
            with self._state_lock:
                if job.task_id in self._canceled:
                    # A queued job canceled before a worker picked it up is skipped.
                    self._canceled.discard(job.task_id)
                    continue
                self.tasks.update(
                    job.task_id,
                    status=TaskState.RUNNING.value,
                    started=True,
                )
                self._audit(job.task_id, "task.running", {"attempt": job.attempt})
            try:
                result = self._run_with_timeout(job.run)
                with self._state_lock:
                    if self._discard_if_canceled(job):
                        continue
                    status = self._status_from_result(result)
                    self.tasks.update(
                        job.task_id,
                        status=status,
                        output=result if isinstance(result, dict) else {"result": result},
                        finished=True,
                    )
                    self._audit(
                        job.task_id,
                        "task.finished",
                        {"status": status, "execution_mode": self.mode},
                    )
            except FutureTimeoutError:
                with self._state_lock:
                    if self._discard_if_canceled(job):
                        continue
                    self.tasks.update(
                        job.task_id,
                        status=TaskState.TIMEOUT.value,
                        error=f"task exceeded {self.task_timeout_ms} ms",
                        finished=True,
                    )
                    self._audit(
                        job.task_id,
                        "task.timeout",
                        {"timeout_ms": self.task_timeout_ms},
                    )
            except Exception as exc:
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
                retry_allowed = job.attempt <= self.max_retries
                with self._state_lock:
                    if self._discard_if_canceled(job):
                        continue
                    if retry_allowed:
                        self._audit(
                            job.task_id,
                            "task.retry",
                            {
                                "attempt": job.attempt,
                                "error_type": type(exc).__name__,
                                "backoff_ms": self.retry_backoff_ms,
                            },
                        )
                        self.tasks.update(
                            job.task_id,
                            status=TaskState.QUEUED.value,
                            error=f"{type(exc).__name__}: {exc}",
                            output={
                                "status": TaskState.QUEUED.value,
                                "failure_detail": failure_payload,
                            },
                        )
                    else:
                        self.tasks.update(
                            job.task_id,
                            status=TaskState.FAILED.value,
                            error=f"{type(exc).__name__}: {exc}",
                            output={
                                "status": TaskState.FAILED.value,
                                "failure_detail": failure_payload,
                            },
                            finished=True,
                        )
                        self._audit(
                            job.task_id,
                            "task.failed",
                            {"error_type": type(exc).__name__},
                        )
                if retry_allowed:
                    if self.retry_backoff_ms:
                        time.sleep(self.retry_backoff_ms / 1000.0)
                    with self._state_lock:
                        if job.task_id in self._canceled:
                            continue
                    self._queue.put(
                        QueuedJob(
                            task_id=job.task_id,
                            run=job.run,
                            attempt=job.attempt + 1,
                        )
                    )

    def _discard_if_canceled(self, job: QueuedJob) -> bool:
        """Drop a finished result if the task was canceled while it was running.

        Must be called with _state_lock held; the lock is re-entrant because
        this helper also writes an audit record.
        """

        if job.task_id not in self._canceled:
            return False
        self._canceled.discard(job.task_id)
        self._audit(
            job.task_id,
            "task.canceled_result_discarded",
            {"attempt": job.attempt, "execution_mode": self.mode},
        )
        return True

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
        if value in {"failed", "failed_quality_gate", "error"}:
            return TaskState.FAILED.value
        if value in {"partial", "succeeded_with_suspect", "suspect"}:
            return TaskState.PARTIAL.value
        return TaskState.SUCCESS.value

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        for _ in self._workers:
            self._queue.put(None)
        for thread in self._workers:
            thread.join(timeout=timeout)
        self._workers.clear()

    def run_forever(self) -> None:
        self.start()
        try:
            while not self._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            self.stop()

    def _audit(self, task_id: str, action: str, detail: dict[str, Any]) -> None:
        if self.audit is None:
            return
        task = self.tasks.get(task_id)
        if not task:
            return
        self.audit.log(
            action,
            tenant_id=task.get("tenant_id") or "unknown",
            user_id=task.get("user_id") or "unknown",
            trace_id=task.get("trace_id") or task_id,
            resource_type="task",
            resource_id=task_id,
            detail=detail,
        )
