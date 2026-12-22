from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from app.core.observability.logging import log_event
from app.domain.errors import ValidationError
from app.domain.ids import iso_now, new_id, utc_now


def _iso_at(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _next_run(seconds: float) -> str:
    return _iso_at(utc_now() + timedelta(seconds=max(0.0, float(seconds))))


class SchedulerService:
    """Database-backed interval/one-shot job scheduler with leases and retry."""

    def __init__(self, db: Any, *, tick_seconds: float = 1.0) -> None:
        self.db = db
        self.tick_seconds = max(0.05, float(tick_seconds or 1.0))

    def register_job(
        self,
        *,
        name: str,
        job_type: str,
        interval_seconds: float = 0.0,
        payload: Mapping[str, Any] | None = None,
        run_at: str | None = None,
        enabled: bool = True,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        clean_type = str(job_type or "").strip()
        if not clean_name or not clean_type:
            raise ValidationError("scheduled job name and job_type are required")
        if max_attempts < 1:
            raise ValidationError("max_attempts must be >= 1")
        existing = self.get_job_by_name(clean_name)
        now = iso_now()
        next_run_at = run_at or _next_run(interval_seconds or 0.0)
        payload_json = json.dumps(dict(payload or {}), ensure_ascii=False, default=str)
        if existing is None:
            job_id = new_id("sched")
            self.db.execute(
                "INSERT INTO scheduled_job "
                "(id, name, job_type, payload_json, interval_seconds, next_run_at, enabled, "
                " attempts, max_attempts, last_run_at, last_status, last_error, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, NULL, NULL, NULL, ?, ?)",
                (
                    job_id,
                    clean_name,
                    clean_type,
                    payload_json,
                    max(0, int(interval_seconds or 0)),
                    next_run_at,
                    1 if enabled else 0,
                    int(max_attempts),
                    now,
                    now,
                ),
            )
        else:
            job_id = str(existing["id"])
            self.db.execute(
                "UPDATE scheduled_job SET job_type = ?, payload_json = ?, interval_seconds = ?, "
                "next_run_at = ?, enabled = ?, max_attempts = ?, updated_at = ? WHERE id = ?",
                (
                    clean_type,
                    payload_json,
                    max(0, int(interval_seconds or 0)),
                    next_run_at,
                    1 if enabled else 0,
                    int(max_attempts),
                    now,
                    job_id,
                ),
            )
        return self.get_job(job_id) or {}

    @staticmethod
    def _decode(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        raw = item.pop("payload_json", None)
        try:
            item["payload"] = json.loads(raw) if raw else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            item["payload"] = {}
        item["enabled"] = bool(int(item.get("enabled") or 0))
        return item

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        return self._decode(
            self.db.fetchone("SELECT * FROM scheduled_job WHERE id = ?", (job_id,))
        )

    def get_job_by_name(self, name: str) -> dict[str, Any] | None:
        return self._decode(
            self.db.fetchone("SELECT * FROM scheduled_job WHERE name = ?", (name,))
        )

    def list_jobs(self, *, enabled: bool | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM scheduled_job"
        params: list[Any] = []
        if enabled is not None:
            sql += " WHERE enabled = ?"
            params.append(1 if enabled else 0)
        sql += " ORDER BY name"
        return [self._decode(row) or {} for row in self.db.fetchall(sql, params)]

    def set_enabled(self, job_id: str, enabled: bool) -> dict[str, Any] | None:
        self.db.execute(
            "UPDATE scheduled_job SET enabled = ?, lease_owner = NULL, lease_expires_at = NULL, "
            "updated_at = ? WHERE id = ?",
            (1 if enabled else 0, iso_now(), job_id),
        )
        return self.get_job(job_id)

    def claim_due(self, *, limit: int = 10, lease_seconds: int = 60) -> list[dict[str, Any]]:
        now = iso_now()
        rows = self.db.fetchall(
            "SELECT id FROM scheduled_job WHERE enabled = 1 AND next_run_at <= ? "
            "AND (lease_expires_at IS NULL OR lease_expires_at <= ?) "
            "ORDER BY next_run_at, name LIMIT ?",
            (now, now, max(1, min(int(limit or 10), 100))),
        )
        claimed: list[dict[str, Any]] = []
        for row in rows:
            job_id = str(row["id"])
            owner = f"scheduler:{new_id('lease')}"
            expires = _next_run(int(lease_seconds or 60))
            updated = self.db.fetchone(
                "UPDATE scheduled_job SET lease_owner = ?, lease_expires_at = ?, "
                "attempts = attempts + 1, updated_at = ? "
                "WHERE id = ? AND enabled = 1 AND next_run_at <= ? "
                "AND (lease_expires_at IS NULL OR lease_expires_at <= ?) RETURNING *",
                (owner, expires, iso_now(), job_id, now, now),
            )
            if updated is not None:
                claimed.append(self._decode(updated) or {})
        return claimed

    def complete(self, job_id: str, lease_owner: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM scheduled_job WHERE id = ? AND lease_owner = ?",
            (job_id, lease_owner),
        )
        if row is None:
            return None
        now = iso_now()
        interval = int(row.get("interval_seconds") or 0)
        if interval > 0:
            self.db.execute(
                "UPDATE scheduled_job SET next_run_at = ?, attempts = 0, lease_owner = NULL, "
                "lease_expires_at = NULL, last_run_at = ?, last_status = 'success', "
                "last_error = NULL, updated_at = ? WHERE id = ? AND lease_owner = ?",
                (_next_run(interval), now, now, job_id, lease_owner),
            )
        else:
            self.db.execute(
                "UPDATE scheduled_job SET enabled = 0, attempts = 0, lease_owner = NULL, "
                "lease_expires_at = NULL, last_run_at = ?, last_status = 'success', "
                "last_error = NULL, updated_at = ? WHERE id = ? AND lease_owner = ?",
                (now, now, job_id, lease_owner),
            )
        return self.get_job(job_id)

    def fail(
        self,
        job_id: str,
        lease_owner: str,
        error: str,
        *,
        retryable: bool = True,
        backoff_seconds: float = 2.0,
    ) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM scheduled_job WHERE id = ? AND lease_owner = ?",
            (job_id, lease_owner),
        )
        if row is None:
            return None
        attempts = int(row.get("attempts") or 0)
        max_attempts = int(row.get("max_attempts") or 1)
        now = iso_now()
        if retryable and attempts < max_attempts:
            self.db.execute(
                "UPDATE scheduled_job SET next_run_at = ?, lease_owner = NULL, "
                "lease_expires_at = NULL, last_run_at = ?, last_status = 'retry', "
                "last_error = ?, updated_at = ? WHERE id = ? AND lease_owner = ?",
                (
                    _next_run(backoff_seconds * max(1, attempts)),
                    now,
                    str(error)[:500],
                    now,
                    job_id,
                    lease_owner,
                ),
            )
        else:
            self.db.execute(
                "UPDATE scheduled_job SET enabled = 0, lease_owner = NULL, "
                "lease_expires_at = NULL, last_run_at = ?, last_status = 'failed', "
                "last_error = ?, updated_at = ? WHERE id = ? AND lease_owner = ?",
                (now, str(error)[:500], now, job_id, lease_owner),
            )
        return self.get_job(job_id)

    def run_due(
        self,
        handlers: Mapping[str, Callable[[dict[str, Any]], Any]],
        *,
        limit: int = 10,
        lease_seconds: int = 60,
        backoff_seconds: float = 2.0,
    ) -> dict[str, Any]:
        jobs = self.claim_due(limit=limit, lease_seconds=lease_seconds)
        succeeded = 0
        retried = 0
        failed = 0
        for job in jobs:
            handler = handlers.get(str(job.get("job_type") or ""))
            if handler is None:
                updated = self.fail(
                    str(job["id"]), str(job["lease_owner"]),
                    f"no scheduler handler for job_type: {job.get('job_type')}",
                    retryable=False,
                )
                failed += 1 if updated else 0
                continue
            try:
                handler(job)
            except Exception as exc:
                updated = self.fail(
                    str(job["id"]), str(job["lease_owner"]),
                    f"{type(exc).__name__}: {exc}",
                    retryable=True, backoff_seconds=backoff_seconds,
                )
                if updated and updated.get("last_status") == "failed":
                    failed += 1
                elif updated:
                    retried += 1
                continue
            self.complete(str(job["id"]), str(job["lease_owner"]))
            succeeded += 1
        return {"claimed": len(jobs), "succeeded": succeeded, "retried": retried, "failed": failed}

    def metrics_summary(self) -> dict[str, Any]:
        try:
            totals = self.db.fetchone(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled, "
                "SUM(CASE WHEN enabled = 1 AND next_run_at <= ? THEN 1 ELSE 0 END) AS due, "
                "SUM(CASE WHEN lease_owner IS NOT NULL THEN 1 ELSE 0 END) AS leased, "
                "SUM(CASE WHEN last_status = 'failed' THEN 1 ELSE 0 END) AS failed, "
                "SUM(CASE WHEN last_status = 'retry' THEN 1 ELSE 0 END) AS retrying "
                "FROM scheduled_job",
                (iso_now(),),
            ) or {}
            by_type = self.db.fetchall(
                "SELECT job_type, COUNT(*) AS n, "
                "SUM(CASE WHEN last_status = 'failed' THEN 1 ELSE 0 END) AS failed "
                "FROM scheduled_job GROUP BY job_type ORDER BY job_type"
            )
        except Exception:
            totals, by_type = {}, []
        return {
            "total": int(totals.get("total") or 0),
            "enabled": int(totals.get("enabled") or 0),
            "due": int(totals.get("due") or 0),
            "leased": int(totals.get("leased") or 0),
            "failed": int(totals.get("failed") or 0),
            "retrying": int(totals.get("retrying") or 0),
            "by_job_type": [
                {
                    "job_type": row.get("job_type"),
                    "count": int(row.get("n") or 0),
                    "failed": int(row.get("failed") or 0),
                }
                for row in by_type
            ],
        }


class SchedulerWorker:
    def __init__(
        self,
        scheduler: SchedulerService,
        handlers: Mapping[str, Callable[[dict[str, Any]], Any]],
        *,
        poll_interval_seconds: float | None = None,
        batch_size: int = 10,
        lease_seconds: int = 60,
    ) -> None:
        self.scheduler = scheduler
        self.handlers = dict(handlers)
        self.poll_interval_seconds = max(
            0.05,
            float(
                poll_interval_seconds
                if poll_interval_seconds is not None
                else scheduler.tick_seconds
            ),
        )
        self.batch_size = max(1, int(batch_size))
        self.lease_seconds = max(1, int(lease_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="heart-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def run_once(self) -> dict[str, Any]:
        return self.scheduler.run_due(
            self.handlers,
            limit=self.batch_size,
            lease_seconds=self.lease_seconds,
        )

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:
                log_event(
                    "scheduler.worker.cycle_failed",
                    level="error",
                    error_type=type(exc).__name__,
                )
            self._stop.wait(self.poll_interval_seconds)
