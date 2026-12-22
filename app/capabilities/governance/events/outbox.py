from __future__ import annotations

import json
import sqlite3
import threading
from datetime import timedelta
from typing import Any, Callable, Mapping, Sequence

from app.core.observability.logging import log_event
from app.domain.errors import ValidationError
from app.domain.ids import iso_now, new_id, utc_now


def _is_integrity_error(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if getattr(exc, "sqlstate", None) == "23505":
        return True
    return type(exc).__name__ in {"IntegrityError", "UniqueViolation"}


def _iso_after_seconds(seconds: float) -> str:
    return (utc_now() + timedelta(seconds=max(0.0, seconds))).isoformat(
        timespec="milliseconds"
    )


class OutboxService:
    """Durable transactional outbox with idempotent enqueue and leased delivery."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def enqueue(
        self,
        *,
        tenant_id: str,
        topic: str,
        payload: Mapping[str, Any],
        aggregate_type: str | None = None,
        aggregate_id: str | None = None,
        idempotency_key: str | None = None,
        max_attempts: int = 5,
        available_at: str | None = None,
    ) -> dict[str, Any]:
        tenant = str(tenant_id or "").strip()
        clean_topic = str(topic or "").strip()
        if not tenant or not clean_topic:
            raise ValidationError("tenant_id and topic are required")
        if max_attempts < 1:
            raise ValidationError("max_attempts must be >= 1")
        key = str(idempotency_key).strip() if idempotency_key is not None else None
        if key == "":
            key = None
        if key is not None:
            existing = self._find_idempotent(tenant, clean_topic, key)
            if existing is not None:
                return existing
        message_id = new_id("outbox")
        now = iso_now()
        payload_json = json.dumps(dict(payload), ensure_ascii=False, default=str)
        try:
            self.db.execute(
                "INSERT INTO outbox_message "
                "(id, tenant_id, topic, aggregate_type, aggregate_id, idempotency_key, "
                " payload_json, status, attempts, max_attempts, available_at, "
                " lease_owner, lease_expires_at, last_error, created_at, updated_at, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, NULL, NULL, NULL, ?, ?, NULL)",
                (
                    message_id,
                    tenant,
                    clean_topic,
                    aggregate_type,
                    aggregate_id,
                    key,
                    payload_json,
                    int(max_attempts),
                    available_at or now,
                    now,
                    now,
                ),
            )
        except Exception as exc:
            if key is not None and _is_integrity_error(exc):
                existing = self._find_idempotent(tenant, clean_topic, key)
                if existing is not None:
                    return existing
            raise
        created = self.get(message_id)
        if created is None:
            raise RuntimeError("outbox message was not persisted")
        created["created"] = True
        return created

    def _find_idempotent(self, tenant_id: str, topic: str, key: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM outbox_message "
            "WHERE tenant_id = ? AND topic = ? AND idempotency_key = ?",
            (tenant_id, topic, key),
        )
        if row is None:
            return None
        item = self._decode(row)
        item["created"] = False
        return item

    @staticmethod
    def _decode(row: Mapping[str, Any]) -> dict[str, Any]:
        item = dict(row)
        raw = item.pop("payload_json", None)
        try:
            item["payload"] = json.loads(raw) if raw else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            item["payload"] = {}
        return item

    def get(self, message_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM outbox_message WHERE id = ?", (message_id,)
        )
        return self._decode(row) if row is not None else None

    def list_messages(
        self, *, tenant_id: str | None = None, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if status is not None:
            conditions.append("status = ?")
            params.append(status)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.db.fetchall(
            "SELECT * FROM outbox_message" + where + " ORDER BY created_at, id LIMIT ?",
            [*params, max(1, min(int(limit), 500))],
        )
        return [self._decode(row) for row in rows]

    def claim(self, *, limit: int = 10, lease_seconds: int = 60) -> list[dict[str, Any]]:
        now = iso_now()
        rows = self.db.fetchall(
            "SELECT id FROM outbox_message "
            "WHERE (status = 'pending' AND (available_at IS NULL OR available_at <= ?)) "
            "OR (status = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?) "
            "ORDER BY created_at, id LIMIT ?",
            (now, now, max(1, min(int(limit), 100))),
        )
        claimed: list[dict[str, Any]] = []
        for row in rows:
            message_id = str(row["id"])
            lease_owner = f"outbox:{new_id('lease')}"
            lease_expires_at = _iso_after_seconds(lease_seconds)
            updated = self.db.fetchone(
                "UPDATE outbox_message SET status = 'processing', lease_owner = ?, "
                "lease_expires_at = ?, attempts = attempts + 1, updated_at = ? "
                "WHERE id = ? AND ((status = 'pending' AND (available_at IS NULL OR available_at <= ?)) "
                "OR (status = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?)) "
                "RETURNING *",
                (lease_owner, lease_expires_at, iso_now(), message_id, now, now),
            )
            if updated is None:
                continue
            item = self._decode(updated)
            if int(item.get("attempts") or 0) > int(item.get("max_attempts") or 1):
                self.db.execute(
                    "UPDATE outbox_message SET status = 'failed', lease_owner = NULL, "
                    "lease_expires_at = NULL, last_error = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'processing' AND lease_owner = ?",
                    (
                        "outbox lease expired after max attempts",
                        iso_now(),
                        message_id,
                        lease_owner,
                    ),
                )
                continue
            claimed.append(item)
        return claimed

    def ack(self, message_id: str, lease_owner: str) -> bool:
        row = self.db.fetchone(
            "UPDATE outbox_message SET status = 'delivered', delivered_at = ?, "
            "lease_owner = NULL, lease_expires_at = NULL, last_error = NULL, updated_at = ? "
            "WHERE id = ? AND status = 'processing' AND lease_owner = ? RETURNING id",
            (iso_now(), iso_now(), message_id, lease_owner),
        )
        return row is not None

    def fail(
        self,
        message_id: str,
        lease_owner: str,
        error: str,
        *,
        retryable: bool = True,
        backoff_seconds: float = 1.0,
    ) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM outbox_message WHERE id = ? AND status = 'processing' AND lease_owner = ?",
            (message_id, lease_owner),
        )
        if row is None:
            return None
        attempts = int(row.get("attempts") or 0)
        max_attempts = int(row.get("max_attempts") or 1)
        now = iso_now()
        if retryable and attempts < max_attempts:
            self.db.execute(
                "UPDATE outbox_message SET status = 'pending', available_at = ?, "
                "lease_owner = NULL, lease_expires_at = NULL, last_error = ?, updated_at = ? "
                "WHERE id = ? AND status = 'processing' AND lease_owner = ?",
                (
                    _iso_after_seconds(backoff_seconds * max(1, attempts)),
                    str(error)[:500],
                    now,
                    message_id,
                    lease_owner,
                ),
            )
        else:
            self.db.execute(
                "UPDATE outbox_message SET status = 'failed', lease_owner = NULL, "
                "lease_expires_at = NULL, last_error = ?, updated_at = ? "
                "WHERE id = ? AND status = 'processing' AND lease_owner = ?",
                (str(error)[:500], now, message_id, lease_owner),
            )
        return self.get(message_id)

    def dispatch_pending(
        self,
        handlers: Mapping[str, Callable[[dict[str, Any]], Any]],
        *,
        limit: int = 10,
        lease_seconds: int = 60,
        backoff_seconds: float = 1.0,
    ) -> dict[str, Any]:
        messages = self.claim(limit=limit, lease_seconds=lease_seconds)
        delivered = 0
        failed = 0
        for message in messages:
            topic = str(message.get("topic") or "")
            handler = handlers.get(topic)
            if handler is None:
                self.fail(
                    str(message["id"]),
                    str(message["lease_owner"]),
                    f"no outbox handler for topic: {topic}",
                    retryable=False,
                )
                failed += 1
                continue
            try:
                handler(message)
            except Exception as exc:
                updated = self.fail(
                    str(message["id"]),
                    str(message["lease_owner"]),
                    f"{type(exc).__name__}: {exc}",
                    retryable=True,
                    backoff_seconds=backoff_seconds,
                )
                failed += int(bool(updated and updated.get("status") == "failed"))
                continue
            if self.ack(str(message["id"]), str(message["lease_owner"])):
                delivered += 1
        return {"claimed": len(messages), "delivered": delivered, "failed": failed}




class OutboxWorker:
    """Background dispatcher that leases and delivers pending outbox messages."""

    def __init__(
        self,
        outbox: OutboxService,
        handlers: Mapping[str, Callable[[dict[str, Any]], Any]],
        *,
        poll_interval_seconds: float = 1.0,
        batch_size: int = 20,
        lease_seconds: int = 60,
    ) -> None:
        self.outbox = outbox
        self.handlers = dict(handlers)
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))
        self.batch_size = max(1, int(batch_size))
        self.lease_seconds = max(1, int(lease_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="heart-outbox-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def run_once(self) -> dict[str, Any]:
        return self.outbox.dispatch_pending(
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
                    "outbox.worker.cycle_failed",
                    level="error",
                    error_type=type(exc).__name__,
                )
            self._stop.wait(self.poll_interval_seconds)


__all__ = ["OutboxService", "OutboxWorker"]
