from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from typing import Any

from app.core.config.settings import Settings
from app.capabilities.governance.events.bus import sanitize_event_payload
from app.domain.errors import GatewayError
from app.domain.ids import iso_now, new_id, sha256_text
from app.domain.ports import AuditPort, DatabasePort


def _is_integrity_error(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if getattr(exc, "sqlstate", None) == "23505":
        return True
    return type(exc).__name__ in {"IntegrityError", "UniqueViolation"}


class ProviderCallbackService:
    """Idempotent provider callback intake with a V1 placeholder signature check."""

    def __init__(
        self,
        db: DatabasePort,
        settings: Settings,
        audit: AuditPort,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit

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
            return False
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

        existing = self.db.fetchone(
            """
            SELECT * FROM provider_callback_receipt
            WHERE provider = ? AND event_id = ?
            """,
            (provider, event_id),
        )
        if existing:
            return {
                "provider": provider,
                "event_id": event_id,
                "task_id": existing.get("task_id"),
                "duplicate": True,
                "status": existing.get("status"),
                "signature_verified": bool(existing.get("signature_verified")),
                "received_at": existing.get("created_at"),
            }

        receipt_id = new_id("callback")
        safe_payload = sanitize_event_payload(payload)
        try:
            self.db.execute(
                """
                INSERT INTO provider_callback_receipt
                  (id, provider, event_id, task_id, payload_json,
                   signature_verified, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'accepted', ?)
                """,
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
        except Exception as exc:
            if not _is_integrity_error(exc):
                raise
            # Race-safe duplicate callback: never process the payload twice.
            duplicate = self.db.fetchone(
                """
                SELECT * FROM provider_callback_receipt
                WHERE provider = ? AND event_id = ?
                """,
                (provider, event_id),
            ) or {}
            return {
                "provider": provider,
                "event_id": event_id,
                "task_id": duplicate.get("task_id"),
                "duplicate": True,
                "status": duplicate.get("status", "accepted"),
                "signature_verified": bool(
                    duplicate.get("signature_verified", False)
                ),
                "received_at": duplicate.get("created_at"),
            }

        self.audit.log(
            "provider.callback.accepted",
            tenant_id=str(payload.get("tenant_id") or "unknown"),
            user_id=str(payload.get("user_id") or "provider"),
            trace_id=str(payload.get("trace_id") or task_id or event_id),
            resource_type="provider_callback",
            resource_id=receipt_id,
            detail={
                "provider": provider,
                "event_id": event_id,
                "task_id": task_id,
                "signature_verified": signature_verified,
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
        }
