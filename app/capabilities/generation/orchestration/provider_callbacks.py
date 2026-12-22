from __future__ import annotations

import hashlib
import hmac
import json
from contextlib import nullcontext
from typing import Any, Callable

from app.capabilities.governance.events.bus import sanitize_event_payload
from app.core.config.settings import Settings
from app.domain.errors import GatewayError
from app.domain.ids import iso_now, new_id, sha256_text
from app.domain.ports import AuditPort, DatabasePort


_SUCCESS_STATUSES = {"succeeded", "success", "completed", "complete", "done", "finished"}
_FAILED_STATUSES = {"failed", "failure", "error"}
_TIMEOUT_STATUSES = {"timeout", "timed_out"}
_CANCELED_STATUSES = {"canceled", "cancelled"}


class ProviderCallbackService:
    """Idempotent, signed provider callback intake with resumable polling tasks."""

    def __init__(
        self,
        db: DatabasePort,
        settings: Settings,
        audit: AuditPort,
        wake: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.wake = wake

    @staticmethod
    def _canonical(payload: dict[str, Any]) -> str:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    def _verify_signature(self, payload: dict[str, Any], signature: str | None) -> bool:
        secret = self.settings.callback_signing_secret
        if not secret:
            raise GatewayError(
                "provider callback signing secret is not configured",
                code="callback_signing_not_configured",
                status_code=503,
            )
        if not signature:
            raise GatewayError(
                "provider callback signature is required",
                code="callback_signature_invalid",
                status_code=401,
            )
        expected = hmac.new(
            secret.encode("utf-8"),
            self._canonical(payload).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, signature.strip()):
            raise GatewayError(
                "provider callback signature is invalid",
                code="callback_signature_invalid",
                status_code=401,
            )
        return True

    @staticmethod
    def _event_id(payload: dict[str, Any]) -> str:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        value = (
            payload.get("event_id")
            or payload.get("id")
            or payload.get("eventId")
            or data.get("event_id")
            or data.get("id")
        )
        if value:
            return str(value)
        return f"event_{sha256_text(ProviderCallbackService._canonical(payload))[:24]}"

    @staticmethod
    def _task_id(payload: dict[str, Any]) -> str | None:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        value = (
            payload.get("task_id")
            or payload.get("taskId")
            or data.get("task_id")
            or data.get("taskId")
        )
        return str(value) if value else None

    @staticmethod
    def _callback_status(payload: dict[str, Any]) -> str | None:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        values = (
            payload.get("status"),
            payload.get("state"),
            payload.get("task_status"),
            data.get("status"),
            data.get("state"),
            data.get("task_status"),
        )
        for value in values:
            normalized = str(value or "").strip().casefold()
            if not normalized:
                continue
            if normalized in _SUCCESS_STATUSES:
                return "success"
            if normalized in _FAILED_STATUSES:
                return "failed"
            if normalized in _TIMEOUT_STATUSES:
                return "timeout"
            if normalized in _CANCELED_STATUSES:
                return "canceled"
            return None
        return None

    def _find_receipt(self, provider: str, event_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM provider_callback_receipt "
            "WHERE provider = ? AND event_id = ?",
            (provider, event_id),
        )
        return dict(row) if row else None

    def _existing_receipt_result(
        self, provider: str, event_id: str, existing: dict[str, Any]
    ) -> dict[str, Any]:
        task = None
        task_id = existing.get("task_id")
        if task_id:
            task = self.db.fetchone(
                "SELECT tenant_id, user_id, status FROM task_run WHERE id = ?",
                (str(task_id),),
            )
        result = {
            "provider": provider,
            "event_id": event_id,
            "task_id": task_id,
            "duplicate": True,
            "status": existing.get("status"),
            "signature_verified": bool(existing.get("signature_verified")),
            "received_at": existing.get("created_at"),
        }
        if task:
            result["tenant_id"] = task.get("tenant_id")
            result["user_id"] = task.get("user_id")
            result["task_status"] = task.get("status")
        return result

    def _requeue_polling_task(
        self, *, provider: str, task_id: str, event_id: str, safe_payload: dict[str, Any]
    ) -> dict[str, Any]:
        task = self.db.fetchone(
            "SELECT id, tenant_id, user_id, status FROM task_run WHERE id = ?",
            (task_id,),
        )
        base: dict[str, Any] = {
            "tenant_id": task.get("tenant_id") if task else None,
            "user_id": task.get("user_id") if task else None,
            "task_status": task.get("status") if task else None,
            "task_applied": False,
        }
        if task is None:
            return {**base, "apply_reason": "task_not_found"}
        pending = self.db.fetchone(
            "SELECT callback_event_id FROM generation_pending WHERE task_id = ?",
            (task_id,),
        )
        if pending is None:
            return self._apply_terminal_to_legacy_task(
                provider=provider,
                task=task,
                safe_payload=safe_payload,
                base=base,
            )
        if str(task.get("status") or "") != "polling":
            return {**base, "apply_reason": "task_not_polling"}
        if self._callback_status(safe_payload) is None:
            return {**base, "apply_reason": "non_terminal_callback"}
        if pending.get("callback_event_id"):
            return {**base, "apply_reason": "callback_already_applied"}
        now = iso_now()
        updated_job = self.db.fetchone(
            "UPDATE task_queue_job SET state = 'queued', available_at = ?, "
            "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, "
            "lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
            "WHERE task_id = ? AND state = 'polling' RETURNING task_id",
            (now, now, task_id),
        )
        if updated_job is None:
            return {**base, "apply_reason": "task_not_polling"}
        claimed = self.db.fetchone(
            "UPDATE generation_pending SET callback_event_id = ?, updated_at = ? "
            "WHERE task_id = ? AND callback_event_id IS NULL RETURNING task_id",
            (event_id, now, task_id),
        )
        if claimed is None:
            raise GatewayError(
                "generation callback was already applied",
                code="callback_already_applied",
                status_code=409,
                details={"task_id": task_id},
            )
        self.audit.log(
            "provider.callback.resume_queued",
            tenant_id=str(task.get("tenant_id") or "unknown"),
            user_id=str(task.get("user_id") or "provider"),
            trace_id=task_id,
            resource_type="task",
            resource_id=task_id,
            detail={"provider": provider, "event_id": event_id, "task_id": task_id},
        )
        return {
            **base,
            "task_status": "polling",
            "task_applied": True,
            "apply_reason": None,
            "resume_queued": True,
        }

    def _apply_terminal_to_legacy_task(
        self,
        *,
        provider: str,
        task: dict[str, Any],
        safe_payload: dict[str, Any],
        base: dict[str, Any],
    ) -> dict[str, Any]:
        task_id = str(task.get("id") or "")
        if str(task.get("status") or "") != "polling":
            return {**base, "apply_reason": "task_not_polling"}
        target_status = self._callback_status(safe_payload)
        if target_status is None:
            return {**base, "apply_reason": "non_terminal_callback"}
        now = iso_now()
        error = (
            f"provider callback status: {target_status}"
            if target_status in {"failed", "timeout"}
            else None
        )
        output = {
            "provider": provider,
            "callback": safe_payload,
            "status": target_status,
        }
        updated = self.db.fetchone(
            "UPDATE task_run SET status = ?, output_json = ?, error = ?, finished_at = ? "
            "WHERE id = ? AND status = 'polling' RETURNING id",
            (
                target_status,
                json.dumps(output, ensure_ascii=False, default=str),
                error,
                now,
                task_id,
            ),
        )
        if updated is None:
            return {**base, "apply_reason": "task_state_changed"}
        job_state = {
            "success": "completed",
            "failed": "failed",
            "timeout": "failed",
            "canceled": "canceled",
        }[target_status]
        self.db.execute(
            "UPDATE task_queue_job SET state = ?, lease_owner = NULL, "
            "lease_expires_at = NULL, last_error = ?, updated_at = ? "
            "WHERE task_id = ? AND state IN ('queued', 'leased', 'polling')",
            (job_state, error, now, task_id),
        )
        self.audit.log(
            "provider.callback.applied",
            tenant_id=str(task.get("tenant_id") or "unknown"),
            user_id=str(task.get("user_id") or "provider"),
            trace_id=task_id,
            resource_type="task",
            resource_id=task_id,
            detail={"provider": provider, "task_id": task_id, "status": target_status},
        )
        return {
            **base,
            "task_status": target_status,
            "task_applied": True,
            "apply_reason": None,
        }

    def handle(
        self,
        provider: str,
        payload: dict[str, Any],
        signature: str | None = None,
    ) -> dict[str, Any]:
        provider = provider.strip().casefold()
        signature_verified = self._verify_signature(payload, signature)
        event_id = self._event_id(payload)
        task_id = self._task_id(payload)
        safe_payload = sanitize_event_payload(payload)
        receipt_id = new_id("callback")
        applied: dict[str, Any] = {}
        wake_task_id: str | None = None
        transaction = getattr(self.db, "transaction", None)
        with transaction() if callable(transaction) else nullcontext():
            existing = self._find_receipt(provider, event_id)
            if existing:
                return self._existing_receipt_result(provider, event_id, existing)
            created = self.db.fetchone(
                "INSERT INTO provider_callback_receipt "
                "(id, provider, event_id, task_id, payload_json, signature_verified, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'accepted', ?) "
                "ON CONFLICT (provider, event_id) DO NOTHING RETURNING id",
                (
                    receipt_id,
                    provider,
                    event_id,
                    task_id,
                    json.dumps(safe_payload, ensure_ascii=False, default=str),
                    1 if signature_verified else 0,
                    iso_now(),
                ),
            )
            if created is None:
                duplicate = self._find_receipt(provider, event_id) or {}
                return self._existing_receipt_result(provider, event_id, duplicate)
            if task_id:
                applied = self._requeue_polling_task(
                    provider=provider,
                    task_id=task_id,
                    event_id=event_id,
                    safe_payload=safe_payload,
                )
            else:
                applied = {"task_applied": False, "apply_reason": "missing_task_id"}
            if applied.get("resume_queued"):
                wake_task_id = task_id
        if wake_task_id and callable(self.wake):
            try:
                self.wake(wake_task_id)
            except Exception:
                pass
        audit_tenant = str(applied.get("tenant_id") or payload.get("tenant_id") or "unknown")
        self.audit.log(
            "provider.callback.accepted",
            tenant_id=audit_tenant,
            user_id=str(applied.get("user_id") or payload.get("user_id") or "provider"),
            trace_id=str(payload.get("trace_id") or task_id or event_id),
            resource_type="provider_callback",
            resource_id=receipt_id,
            detail={
                "provider": provider,
                "event_id": event_id,
                "task_id": task_id,
                "signature_verified": signature_verified,
                "task_applied": bool(applied.get("task_applied")),
            },
        )
        return {
            "provider": provider,
            "event_id": event_id,
            "task_id": task_id,
            "duplicate": False,
            "status": "accepted",
            "signature_verified": signature_verified,
            "received_at": iso_now(),
            **applied,
        }


__all__ = ["ProviderCallbackService"]
