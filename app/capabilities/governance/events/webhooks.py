"""V4-2 webhook subscriptions, HMAC signatures, retries and delivery logs."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Mapping
from urllib.parse import urlsplit

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id

_SENSITIVE_SECRET_REF = "env:MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET"


class WebhookService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
        http_client: Any | None = None,
        sleep_fn: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.http_client = http_client
        self.sleep_fn = sleep_fn or time.sleep

    # -- subscription management ---------------------------------------
    def _validate_url(self, url: str) -> str:
        value = str(url or "").strip()
        try:
            parts = urlsplit(value)
        except Exception:
            raise ValidationError("invalid webhook url")
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValidationError("webhook url must be http(s) with a host")
        host = parts.hostname.lower()
        if host in {"169.254.169.254", "metadata.google.internal", "fd00:ec2::254"}:
            raise ValidationError("webhook url is not allowed")
        if host.startswith("169.254."):
            raise ValidationError("webhook url is not allowed")
        from app.capabilities.governance.compliance.url_guard import UrlGuard

        guard_result = UrlGuard(self.settings).validate(value, purpose="webhook")
        if not guard_result.get("allowed"):
            raise ValidationError(
                "webhook url is not allowed",
                details={"reason": guard_result.get("reason")},
            )
        return value

    def _safe_secret_ref(self, secret_ref: str | None) -> str | None:
        configured = getattr(self.settings, "webhook_signing_secret", None)
        if secret_ref:
            value = str(secret_ref)
            if configured and configured in value:
                return _SENSITIVE_SECRET_REF
            return value[:200]
        if configured:
            return _SENSITIVE_SECRET_REF
        return None

    def _public_subscription(self, row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            event_types = json.loads(row.get("event_types_json") or "[]")
        except (TypeError, ValueError):
            event_types = []
        return {
            "id": row["id"],
            "subscription_id": row["id"],
            "tenant_id": row["tenant_id"],
            "url": row["url"],
            "event_types": event_types,
            "secret_ref": row.get("secret_ref"),
            "status": row.get("status"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def create_subscription(
        self,
        *,
        tenant_id: str,
        url: str,
        event_types: list[str] | None = None,
        secret_ref: str | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        safe_url = self._validate_url(url)
        normalized_status = str(status or "active").strip().casefold()
        if normalized_status not in {"active", "disabled"}:
            raise ValidationError("invalid webhook subscription status")
        types = [
            str(item).strip()
            for item in (event_types or [])
            if str(item).strip()
        ]
        subscription_id = new_id("whsub")
        now = iso_now()
        self.db.execute(
            """
            INSERT INTO webhook_subscription
              (id, tenant_id, url, event_types_json, secret_ref, status,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                subscription_id,
                tenant_id,
                safe_url,
                json.dumps(types, ensure_ascii=False),
                self._safe_secret_ref(secret_ref),
                normalized_status,
                now,
                now,
            ),
        )
        row = self.db.fetchone(
            "SELECT * FROM webhook_subscription WHERE id = ?", (subscription_id,)
        )
        public = self._public_subscription(row or {})
        self._audit(
            "webhook.subscription.created",
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            detail={"subscription_id": subscription_id, "event_types": types, "status": normalized_status},
        )
        if self.metrics is not None:
            try:
                self.metrics.incr("webhook.subscription.created")
            except Exception:
                pass
        return public

    def list_subscriptions(
        self, tenant_id: str, *, status: str | None = None
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?", "status != 'deleted'"]
        params: list[Any] = [tenant_id]
        if status:
            conditions.append("status = ?")
            params.append(str(status))
        rows = self.db.fetchall(
            "SELECT * FROM webhook_subscription WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC",
            params,
        )
        items = [self._public_subscription(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def get_subscription(self, subscription_id: str, tenant_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM webhook_subscription WHERE id = ? AND tenant_id = ?",
            (subscription_id, tenant_id),
        )
        return self._public_subscription(row) if row else None

    def delete_subscription(self, subscription_id: str, *, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM webhook_subscription WHERE id = ? AND tenant_id = ?",
            (subscription_id, tenant_id),
        )
        if not row:
            raise NotFoundError(
                "webhook subscription not found",
                details={"subscription_id": subscription_id},
            )
        now = iso_now()
        self.db.execute(
            "UPDATE webhook_subscription SET status = 'deleted', updated_at = ? WHERE id = ?",
            (now, subscription_id),
        )
        self._audit(
            "webhook.subscription.deleted",
            tenant_id=tenant_id,
            subscription_id=subscription_id,
            detail={"subscription_id": subscription_id},
        )
        return {"id": subscription_id, "deleted": True, "status": "deleted"}

    # -- signing / sending --------------------------------------------
    def _signature(self, timestamp: str, body: bytes) -> str | None:
        secret = getattr(self.settings, "webhook_signing_secret", None)
        if not secret:
            return None
        message = timestamp.encode("ascii") + b"." + body
        digest = hmac.new(str(secret).encode("utf-8"), message, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    def _send(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        timeout = max(0.1, float(getattr(self.settings, "webhook_timeout_ms", 5000)) / 1000.0)
        if self.http_client is not None:
            response = self.http_client.post(
                url, content=body, headers=headers, timeout=timeout
            )
        else:
            import httpx  # lazy optional transport

            with httpx.Client(timeout=timeout) as client:
                response = client.post(url, content=body, headers=headers, timeout=timeout)
        return int(getattr(response, "status_code", 0) or 0)

    @staticmethod
    def _event_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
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

    def _delivery_public(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "delivery_id": row["id"],
            "tenant_id": row.get("tenant_id"),
            "event_id": row.get("event_id"),
            "subscription_id": row.get("subscription_id"),
            "event_type": row.get("event_type"),
            "url": row.get("url"),
            "status": row.get("status"),
            "attempts": int(row.get("attempts") or 0),
            "response_status": row.get("response_status"),
            "error": row.get("error"),
            "duration_ms": int(row.get("duration_ms") or 0),
            "signature_present": bool(row.get("signature_present")),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def _find_dlq(self, tenant_id: str, event_id: str, consumer_name: str) -> dict[str, Any] | None:
        return self.db.fetchone(
            "SELECT * FROM event_dlq WHERE tenant_id = ? AND event_id = ? "
            "AND consumer_name = ? AND status = 'open' ORDER BY created_at DESC LIMIT 1",
            (tenant_id, event_id, consumer_name),
        )

    def _record_webhook_dlq(
        self,
        *,
        tenant_id: str,
        event: Mapping[str, Any],
        subscription_id: str,
        delivery_id: str,
        reason: str,
        attempts: int,
        now: str,
    ) -> str | None:
        if not bool(getattr(self.settings, "dlq_enabled", True)):
            return None
        consumer_name = f"webhook:{subscription_id}"
        existing = self._find_dlq(tenant_id, str(event.get("event_id")), consumer_name)
        payload_json = json.dumps(
            {
                "event": dict(event),
                "subscription_id": subscription_id,
                "delivery_id": delivery_id,
            },
            ensure_ascii=False,
            default=str,
        )
        if existing:
            self.db.execute(
                "UPDATE event_dlq SET reason = ?, payload_json = ?, attempts = ?, "
                "trace_id = ?, status = 'open', updated_at = ? WHERE id = ?",
                (
                    reason[:500],
                    payload_json,
                    attempts,
                    event.get("trace_id"),
                    now,
                    existing["id"],
                ),
            )
            return str(existing["id"])
        dlq_id = new_id("dlq")
        self.db.execute(
            """
            INSERT INTO event_dlq
              (id, tenant_id, event_id, event_type, consumer_name, reason,
               trace_id, payload_json, attempts, status, replay_count,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, ?, ?)
            """,
            (
                dlq_id,
                tenant_id,
                str(event.get("event_id")),
                str(event.get("event_type")),
                consumer_name,
                reason[:500],
                event.get("trace_id"),
                payload_json,
                attempts,
                now,
                now,
            ),
        )
        return dlq_id

    def _attempt_delivery(
        self,
        delivery_id: str,
        subscription: Mapping[str, Any],
        event: Mapping[str, Any],
    ) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM event_delivery WHERE id = ?", (delivery_id,))
        if not row:
            raise NotFoundError("webhook delivery not found", details={"delivery_id": delivery_id})
        base_attempts = int(row.get("attempts") or 0)
        max_retries = max(0, int(getattr(self.settings, "webhook_max_retries", 3) or 0))
        backoff_ms = max(0, int(getattr(self.settings, "webhook_retry_backoff_ms", 500) or 0))
        body = json.dumps(dict(event), ensure_ascii=False, default=str, sort_keys=True).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = self._signature(timestamp, body)
        headers = {
            "Content-Type": "application/json",
            "X-Memory-Gateway-Event-Id": str(event.get("event_id") or ""),
            "X-Memory-Gateway-Timestamp": timestamp,
            "X-Memory-Gateway-Delivery-Id": delivery_id,
        }
        if signature:
            headers["X-Memory-Gateway-Signature"] = signature
        started = time.perf_counter()
        last_error: str | None = None
        last_status: int | None = None
        success = False
        final_attempt = base_attempts
        for attempt in range(1, max_retries + 2):
            final_attempt = base_attempts + attempt
            try:
                status_code = self._send(str(subscription["url"]), body, dict(headers))
                last_status = status_code
                if 200 <= status_code < 300:
                    success = True
                    last_error = None
                    break
                last_error = f"http_status:{status_code}"
            except Exception as exc:
                last_error = f"{type(exc).__name__}:{str(exc)[:200]}"
            if attempt <= max_retries:
                delay = backoff_ms / 1000.0 * attempt
                if delay > 0:
                    try:
                        self.sleep_fn(delay)
                    except Exception:
                        pass
        duration_ms = int((time.perf_counter() - started) * 1000)
        now = iso_now()
        tenant_id = str(row["tenant_id"])
        if success:
            self.db.execute(
                """
                UPDATE event_delivery
                   SET status = 'success', attempts = ?, response_status = ?,
                       error = NULL, duration_ms = ?, signature_present = ?,
                       updated_at = ?
                 WHERE id = ?
                """,
                (
                    final_attempt,
                    last_status,
                    duration_ms,
                    1 if signature else 0,
                    now,
                    delivery_id,
                ),
            )
            self.db.execute(
                "UPDATE event_dlq SET status = 'replayed', updated_at = ? "
                "WHERE tenant_id = ? AND event_id = ? AND consumer_name = ? AND status = 'open'",
                (
                    now,
                    tenant_id,
                    str(event.get("event_id")),
                    f"webhook:{subscription['id']}",
                ),
            )
            self._audit(
                "webhook.delivery.succeeded",
                tenant_id=tenant_id,
                detail={
                    "delivery_id": delivery_id,
                    "subscription_id": subscription["id"],
                    "event_id": event.get("event_id"),
                    "attempts": final_attempt,
                    "response_status": last_status,
                    "duration_ms": duration_ms,
                },
            )
            if self.metrics is not None:
                try:
                    self.metrics.incr("webhook.delivery.succeeded")
                except Exception:
                    pass
        else:
            exhausted = final_attempt > 0
            status_value = "dlq" if bool(getattr(self.settings, "dlq_enabled", True)) else "failed"
            self.db.execute(
                """
                UPDATE event_delivery
                   SET status = ?, attempts = ?, response_status = ?, error = ?,
                       duration_ms = ?, signature_present = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    status_value,
                    final_attempt,
                    last_status,
                    (last_error or "delivery_failed")[:500],
                    duration_ms,
                    1 if signature else 0,
                    now,
                    delivery_id,
                ),
            )
            if status_value == "dlq":
                self._record_webhook_dlq(
                    tenant_id=tenant_id,
                    event=event,
                    subscription_id=str(subscription["id"]),
                    delivery_id=delivery_id,
                    reason=last_error or "delivery_failed",
                    attempts=final_attempt,
                    now=now,
                )
            self._audit(
                "webhook.delivery.failed",
                tenant_id=tenant_id,
                detail={
                    "delivery_id": delivery_id,
                    "subscription_id": subscription["id"],
                    "event_id": event.get("event_id"),
                    "attempts": final_attempt,
                    "error": last_error,
                    "status": status_value,
                },
            )
            if self.metrics is not None:
                try:
                    self.metrics.incr("webhook.delivery.failed")
                except Exception:
                    pass
        updated = self.db.fetchone(
            "SELECT * FROM event_delivery WHERE id = ?", (delivery_id,)
        )
        return self._delivery_public(updated or row)

    def deliver_event(self, event: Mapping[str, Any]) -> list[dict[str, Any]]:
        if not bool(getattr(self.settings, "webhook_enabled", False)):
            return []
        tenant_id = str(event.get("tenant_id") or "")
        event_type = str(event.get("event_type") or "")
        if not tenant_id:
            return []
        rows = self.db.fetchall(
            "SELECT * FROM webhook_subscription WHERE tenant_id = ? AND status = 'active'",
            (tenant_id,),
        )
        results = []
        for row in rows:
            try:
                types = json.loads(row.get("event_types_json") or "[]")
            except (TypeError, ValueError):
                types = []
            if types and "*" not in types and event_type not in types:
                continue
            now = iso_now()
            delivery_id = new_id("whdel")
            self.db.execute(
                """
                INSERT INTO event_delivery
                  (id, tenant_id, event_id, subscription_id, event_type, url,
                   status, attempts, response_status, error, duration_ms,
                   signature_present, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, NULL, NULL, 0, 0, ?, ?)
                """,
                (
                    delivery_id,
                    tenant_id,
                    str(event.get("event_id") or ""),
                    row["id"],
                    event_type,
                    row.get("url"),
                    now,
                    now,
                ),
            )
            results.append(self._attempt_delivery(delivery_id, dict(row), event))
        return results

    def list_deliveries(
        self,
        tenant_id: str,
        *,
        subscription_id: str | None = None,
        event_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        for column, value in (
            ("subscription_id", subscription_id),
            ("event_id", event_id),
            ("status", status),
        ):
            if value:
                conditions.append(f"{column} = ?")
                params.append(value)
        rows = self.db.fetchall(
            "SELECT * FROM event_delivery WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [self._delivery_public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def retry_delivery(self, delivery_id: str, *, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM event_delivery WHERE id = ? AND tenant_id = ?",
            (delivery_id, tenant_id),
        )
        if not row:
            raise NotFoundError(
                "webhook delivery not found", details={"delivery_id": delivery_id}
            )
        subscription = self.db.fetchone(
            "SELECT * FROM webhook_subscription WHERE id = ? AND tenant_id = ?",
            (row["subscription_id"], tenant_id),
        )
        if not subscription:
            raise NotFoundError("webhook subscription not found")
        event_row = self.db.fetchone(
            "SELECT * FROM event_store WHERE id = ? AND tenant_id = ?",
            (row["event_id"], tenant_id),
        )
        if not event_row:
            raise NotFoundError("event not found", details={"event_id": row["event_id"]})
        return self._attempt_delivery(
            delivery_id, dict(subscription), self._event_from_row(event_row)
        )

    def retry_delivery_by_id(self, delivery_id: str, tenant_id: str) -> dict[str, Any] | None:
        try:
            return self.retry_delivery(delivery_id, tenant_id=tenant_id)
        except Exception:
            return None

    def metrics_summary(self) -> dict[str, Any]:
        subscriptions = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM webhook_subscription WHERE status != 'deleted'"
        ) or {}
        deliveries = self.db.fetchone(
            "SELECT COUNT(*) AS n FROM event_delivery"
        ) or {}
        return {
            "subscriptions": int(subscriptions.get("n") or 0),
            "deliveries": int(deliveries.get("n") or 0),
        }

    def _audit(
        self,
        action: str,
        *,
        tenant_id: str,
        subscription_id: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id,
                user_id="webhook-service",
                trace_id=str(subscription_id or new_id("trace")),
                resource_type="webhook",
                resource_id=str(subscription_id or ""),
                status="warning" if action.endswith("failed") else "ok",
                detail=dict(detail or {}),
            )
        except Exception:
            pass


__all__ = ["WebhookService"]
