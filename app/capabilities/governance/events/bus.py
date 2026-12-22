"""V4-2 local durable event bus with tenant isolation, idempotent consumers, retry and DLQ."""

from __future__ import annotations

import json
import random
import time
from typing import Any, Callable, Mapping

from app.capabilities.governance.events.broker import EventBrokerPublisher
from app.domain.errors import NotFoundError
from app.domain.ids import iso_now, new_id
from app.domain.models.events import EventEnvelope

_SENSITIVE_PARTS = (
    "secret",
    "token",
    "password",
    "api_key",
    "apikey",
    "authorization",
    "signature",
    "credential",
    "raw_prompt",
)


def sanitize_event_payload(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key).casefold()
            if any(part in name for part in _SENSITIVE_PARTS):
                continue
            cleaned[str(key)] = sanitize_event_payload(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_event_payload(item) for item in value]
    if isinstance(value, str):
        # Events are summaries, not raw prompt/content transport.
        return value[:2000]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:2000]


class EventBusService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        broker: EventBrokerPublisher | None = None,
        audit: Any | None = None,
        metrics: Any | None = None,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.broker = broker or EventBrokerPublisher(settings)
        self.audit = audit
        self.metrics = metrics
        self.on_degrade = on_degrade
        self.webhook_service = None
        self.outbox_service = None
        self._subscribers: list[tuple[set[str], str, Callable[[dict[str, Any]], Any]]] = []
        self._degraded_audited = False

    def info(self) -> dict[str, Any]:
        status = self.broker.status()
        if not bool(getattr(self.settings, "event_bus_enabled", True)):
            status = {
                "requested": status["requested"],
                "effective": "disabled",
                "degraded": False,
                "reason": None,
            }
        return status

    def attach_webhook_service(self, webhook_service: Any) -> None:
        self.webhook_service = webhook_service

    def attach_outbox_service(self, outbox_service: Any) -> None:
        self.outbox_service = outbox_service

    def subscribe(
        self,
        event_types: str | list[str] | tuple[str, ...],
        consumer_name: str,
        handler: Callable[[dict[str, Any]], Any],
    ) -> None:
        if isinstance(event_types, str):
            types = {event_types}
        else:
            types = {str(item) for item in event_types}
        if not types:
            types = {"*"}
        # Replace a previous registration with the same consumer name.
        self._subscribers = [
            item for item in self._subscribers if item[1] != consumer_name
        ]
        self._subscribers.append((types, consumer_name, handler))

    def _audit_degrade(self, reason: str) -> None:
        if self._degraded_audited:
            return
        self._degraded_audited = True
        if self.on_degrade is not None:
            try:
                self.on_degrade(reason)
            except Exception:
                pass
        if self.audit is not None:
            try:
                self.audit.log(
                    "event_bus.degraded",
                    tenant_id=str(getattr(self.settings, "default_tenant_id", "tenant_demo")),
                    user_id="event-bus",
                    trace_id=new_id("trace"),
                    resource_type="event_bus",
                    resource_id=self.broker.requested,
                    status="warning",
                    detail={
                        "requested": self.broker.requested,
                        "effective": "local",
                        "reason": reason[:200],
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("event_bus.degraded")
            except Exception:
                pass

    @staticmethod
    def _row_to_event(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (TypeError, ValueError):
            payload = {}
        return {
            "event_id": row["id"],
            "event_type": row.get("event_type"),
            "event_version": row.get("event_version") or "1",
            "tenant_id": row.get("tenant_id"),
            "user_id": row.get("user_id"),
            "project_id": row.get("project_id"),
            "canvas_id": row.get("canvas_id"),
            "task_id": row.get("task_id"),
            "trace_id": row.get("trace_id"),
            "timestamp": row.get("timestamp"),
            "payload": payload if isinstance(payload, dict) else {},
            "idempotency_key": row.get("idempotency_key"),
            "source": row.get("source"),
        }

    def publish(
        self,
        event_type: str,
        *,
        tenant_id: str,
        user_id: str | None = None,
        project_id: str | None = None,
        canvas_id: str | None = None,
        task_id: str | None = None,
        trace_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        source: str = "heart",
        event_version: str = "1",
        auto_dispatch: bool = True,
    ) -> dict[str, Any] | None:
        if not bool(getattr(self.settings, "event_bus_enabled", True)):
            return None
        if not str(tenant_id or "").strip():
            return None
        try:
            event_id = new_id("evt")
            timestamp = iso_now()
            safe_payload = sanitize_event_payload(dict(payload or {}))
            envelope = EventEnvelope(
                event_id=event_id,
                event_type=str(event_type),
                event_version=str(event_version or "1"),
                tenant_id=str(tenant_id),
                user_id=user_id,
                project_id=project_id,
                canvas_id=canvas_id,
                task_id=task_id,
                trace_id=trace_id,
                timestamp=timestamp,
                payload=safe_payload,
                idempotency_key=idempotency_key,
                source=source,
            )
            event = envelope.model_dump()
            self.db.execute(
                """
                INSERT INTO event_store
                  (id, event_type, event_version, tenant_id, user_id, project_id,
                   canvas_id, task_id, trace_id, timestamp, payload_json,
                   idempotency_key, source, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'stored', ?)
                """,
                (
                    event_id,
                    event["event_type"],
                    event["event_version"],
                    event["tenant_id"],
                    event.get("user_id"),
                    event.get("project_id"),
                    event.get("canvas_id"),
                    event.get("task_id"),
                    event.get("trace_id"),
                    timestamp,
                    json.dumps(safe_payload, ensure_ascii=False, default=str),
                    idempotency_key,
                    source,
                    timestamp,
                ),
            )
            # Optional broker publish is best-effort; local storage is authoritative.
            if self.broker.requested not in {"", "local"}:
                ok, reason = self.broker.publish(event)
                if not ok:
                    self._audit_degrade(reason or "broker_publish_failed")
            if auto_dispatch:
                if (
                    bool(getattr(self.settings, "event_bus_async_dispatch_enabled", False))
                    and self.outbox_service is not None
                ):
                    self.outbox_service.enqueue(
                        tenant_id=str(tenant_id),
                        topic="event.dispatch",
                        payload={"event_id": event_id, "tenant_id": str(tenant_id)},
                        aggregate_type="event",
                        aggregate_id=event_id,
                        idempotency_key=f"event.dispatch:{event_id}",
                    )
                else:
                    try:
                        self.dispatch_event(event_id, tenant_id=str(tenant_id))
                    except Exception:
                        pass
            if self.metrics is not None:
                try:
                    self.metrics.incr("event_bus.published", event_type=str(event_type))
                except Exception:
                    pass
            return event
        except Exception:
            return None

    def _receipt(self, event_id: str, consumer_name: str) -> dict[str, Any] | None:
        return self.db.fetchone(
            "SELECT * FROM event_consumer_receipt WHERE consumer_name = ? AND event_id = ?",
            (consumer_name, event_id),
        )

    def _deliver_consumer(
        self,
        event: Mapping[str, Any],
        consumer_name: str,
        handler: Callable[[dict[str, Any]], Any],
    ) -> dict[str, Any]:
        event_id = str(event.get("event_id"))
        tenant_id = str(event.get("tenant_id") or "")
        receipt = self._receipt(event_id, consumer_name)
        if receipt and receipt.get("status") == "processed":
            return {"consumer_name": consumer_name, "status": "duplicate_skipped"}
        max_retries = max(0, int(getattr(self.settings, "webhook_max_retries", 3) or 0))
        backoff_ms = max(0, int(getattr(self.settings, "webhook_retry_backoff_ms", 500) or 0))
        last_error: str | None = None
        attempts = 0
        for attempt in range(1, max_retries + 2):
            attempts = int(receipt.get("attempt") or 0) + attempt if receipt else attempt
            try:
                handler(dict(event))
                now = iso_now()
                if receipt:
                    self.db.execute(
                        "UPDATE event_consumer_receipt SET status = 'processed', attempt = ?, "
                        "error = NULL, processed_at = ? WHERE id = ?",
                        (attempts, now, receipt["id"]),
                    )
                else:
                    self.db.execute(
                        """
                        INSERT INTO event_consumer_receipt
                          (id, tenant_id, consumer_name, event_id, event_type,
                           status, attempt, error, processed_at, created_at)
                        VALUES (?, ?, ?, ?, ?, 'processed', ?, NULL, ?, ?)
                        """,
                        (
                            new_id("receipt"),
                            tenant_id,
                            consumer_name,
                            event_id,
                            event.get("event_type"),
                            attempts,
                            now,
                            now,
                        ),
                    )
                return {"consumer_name": consumer_name, "status": "processed", "attempts": attempts}
            except Exception as exc:
                last_error = f"{type(exc).__name__}:{str(exc)[:200]}"
                if attempt <= max_retries:
                    base_delay = backoff_ms / 1000.0 * (2 ** (attempt - 1))
                    delay = base_delay + random.uniform(0.0, base_delay * 0.25) if base_delay > 0 else 0.0
                    if delay > 0:
                        try:
                            time.sleep(delay)
                        except Exception:
                            pass
        now = iso_now()
        if receipt:
            self.db.execute(
                "UPDATE event_consumer_receipt SET status = 'failed', attempt = ?, "
                "error = ?, processed_at = ? WHERE id = ?",
                (attempts, last_error, now, receipt["id"]),
            )
        else:
            self.db.execute(
                """
                INSERT INTO event_consumer_receipt
                  (id, tenant_id, consumer_name, event_id, event_type, status,
                   attempt, error, processed_at, created_at)
                VALUES (?, ?, ?, ?, ?, 'failed', ?, ?, ?, ?)
                """,
                (
                    new_id("receipt"),
                    tenant_id,
                    consumer_name,
                    event_id,
                    event.get("event_type"),
                    attempts,
                    last_error,
                    now,
                    now,
                ),
            )
        if bool(getattr(self.settings, "dlq_enabled", True)):
            existing = self.db.fetchone(
                "SELECT id FROM event_dlq WHERE tenant_id = ? AND event_id = ? "
                "AND consumer_name = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
                (tenant_id, event_id, consumer_name),
            )
            payload_json = json.dumps(dict(event), ensure_ascii=False, default=str)
            if existing:
                self.db.execute(
                    "UPDATE event_dlq SET reason = ?, attempts = ?, payload_json = ?, "
                    "trace_id = ?, updated_at = ? WHERE id = ?",
                    (
                        (last_error or "consumer_failed")[:500],
                        attempts,
                        payload_json,
                        event.get("trace_id"),
                        now,
                        existing["id"],
                    ),
                )
            else:
                self.db.execute(
                    """
                    INSERT INTO event_dlq
                      (id, tenant_id, event_id, event_type, consumer_name, reason,
                       trace_id, payload_json, attempts, status, replay_count,
                       created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, ?, ?)
                    """,
                    (
                        new_id("dlq"),
                        tenant_id,
                        event_id,
                        event.get("event_type"),
                        consumer_name,
                        (last_error or "consumer_failed")[:500],
                        event.get("trace_id"),
                        payload_json,
                        attempts,
                        now,
                        now,
                    ),
                )
        if self.metrics is not None:
            try:
                self.metrics.incr("event_bus.consumer_failed")
            except Exception:
                pass
        return {
            "consumer_name": consumer_name,
            "status": "dlq" if bool(getattr(self.settings, "dlq_enabled", True)) else "failed",
            "attempts": attempts,
            "error": last_error,
        }

    def dispatch_event(self, event_id: str, *, tenant_id: str | None = None) -> dict[str, Any] | None:
        row = self.db.fetchone("SELECT * FROM event_store WHERE id = ?", (event_id,))
        if not row:
            return None
        if tenant_id is not None and row.get("tenant_id") != tenant_id:
            return None
        event = self._row_to_event(row)
        event_type = str(event.get("event_type") or "")
        consumer_results = []
        for types, consumer_name, handler in list(self._subscribers):
            if event_type in types or "*" in types:
                try:
                    consumer_results.append(
                        self._deliver_consumer(event, consumer_name, handler)
                    )
                except Exception:
                    pass
        webhook_results = []
        if self.webhook_service is not None:
            try:
                webhook_results = self.webhook_service.deliver_event(event)
            except Exception:
                webhook_results = []
        try:
            self.db.execute(
                "UPDATE event_store SET status = 'dispatched' WHERE id = ?", (event_id,)
            )
        except Exception:
            pass
        return {
            "event_id": event_id,
            "consumer_results": consumer_results,
            "webhook_results": webhook_results,
        }

    def list_events(
        self,
        tenant_id: str,
        *,
        event_type: str | None = None,
        task_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        for column, value in (
            ("event_type", event_type),
            ("task_id", task_id),
            ("status", status),
        ):
            if value:
                conditions.append(f"{column} = ?")
                params.append(value)
        rows = self.db.fetchall(
            "SELECT * FROM event_store WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [self._row_to_event(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def list_dlq(
        self, tenant_id: str, *, status: str | None = None, limit: int = 100
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if status:
            conditions.append("status = ?")
            params.append(status)
        rows = self.db.fetchall(
            "SELECT * FROM event_dlq WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = []
        for row in rows:
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except (TypeError, ValueError):
                payload = {}
            items.append(
                {
                    "id": row["id"],
                    "dlq_id": row["id"],
                    "tenant_id": row["tenant_id"],
                    "event_id": row.get("event_id"),
                    "event_type": row.get("event_type"),
                    "consumer_name": row.get("consumer_name"),
                    "reason": row.get("reason"),
                    "trace_id": row.get("trace_id"),
                    "attempts": int(row.get("attempts") or 0),
                    "status": row.get("status"),
                    "replay_count": int(row.get("replay_count") or 0),
                    "payload": payload,
                    "created_at": row.get("created_at"),
                    "updated_at": row.get("updated_at"),
                }
            )
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def replay_dlq(self, dlq_id: str, *, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM event_dlq WHERE id = ? AND tenant_id = ?",
            (dlq_id, tenant_id),
        )
        if not row:
            raise NotFoundError("event DLQ item not found", details={"dlq_id": dlq_id})
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (TypeError, ValueError):
            payload = {}
        now = iso_now()
        success = False
        detail_result: Any = None
        consumer_name = str(row.get("consumer_name") or "")
        if consumer_name.startswith("webhook:"):
            delivery_id = payload.get("delivery_id")
            if delivery_id and self.webhook_service is not None:
                detail_result = self.webhook_service.retry_delivery_by_id(
                    str(delivery_id), tenant_id
                )
                success = bool(
                    detail_result and detail_result.get("status") == "success"
                )
        else:
            handler_entry = next(
                (entry for entry in self._subscribers if entry[1] == consumer_name),
                None,
            )
            if handler_entry is not None:
                event_row = self.db.fetchone(
                    "SELECT * FROM event_store WHERE id = ? AND tenant_id = ?",
                    (row.get("event_id"), tenant_id),
                )
                if event_row:
                    result = self._deliver_consumer(
                        self._row_to_event(event_row),
                        consumer_name,
                        handler_entry[2],
                    )
                    detail_result = result
                    success = result.get("status") == "processed"
        replay_count = int(row.get("replay_count") or 0) + 1
        status_value = "replayed" if success else "open"
        self.db.execute(
            "UPDATE event_dlq SET status = ?, replay_count = ?, updated_at = ? WHERE id = ?",
            (status_value, replay_count, now, dlq_id),
        )
        updated = self.db.fetchone("SELECT * FROM event_dlq WHERE id = ?", (dlq_id,))
        if self.metrics is not None:
            try:
                self.metrics.incr("event_bus.dlq_replay")
            except Exception:
                pass
        return {
            "id": dlq_id,
            "dlq_id": dlq_id,
            "tenant_id": tenant_id,
            "status": status_value,
            "replay_count": replay_count,
            "success": success,
            "result": detail_result,
            "updated_at": now,
            "items": updated and dict(updated),
        }

    def flush(self, *, tenant_id: str | None = None, limit: int = 100) -> dict[str, Any]:
        conditions = ["status != 'dispatched'"]
        params: list[Any] = []
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        rows = self.db.fetchall(
            "SELECT id FROM event_store WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at ASC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        results = []
        for row in rows:
            result = self.dispatch_event(str(row["id"]), tenant_id=tenant_id)
            if result:
                results.append(result)
        return {"tenant_id": tenant_id, "dispatched": len(results), "results": results}

    def metrics_summary(self) -> dict[str, Any]:
        events = self.db.fetchone("SELECT COUNT(*) AS n FROM event_store") or {}
        dlq = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM event_dlq WHERE status = 'open'"
        ) or {}
        receipts = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM event_consumer_receipt WHERE status = 'processed'"
        ) or {}
        return {
            "events": int(events.get("n") or 0),
            "dlq_open": int(dlq.get("n") or 0),
            "processed_receipts": int(receipts.get("n") or 0),
        }


__all__ = ["EventBusService", "sanitize_event_payload"]
