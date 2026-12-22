"""V5-1 idempotency service for generation submissions.

The service lives in the application layer and depends only on domain helpers and
the duck-typed database/audit/metrics ports used throughout the codebase.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from app.domain.errors import GatewayError
from app.domain.ids import iso_now, utc_now

_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class IdempotencyService:
    """Replay completed generation responses for a tenant-scoped request key."""

    def __init__(
        self,
        *,
        db: Any,
        settings: Any,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "idempotency_enabled", True))

    def ttl_hours(self) -> int:
        try:
            value = int(getattr(self.settings, "idempotency_ttl_hours", 24))
        except (TypeError, ValueError):
            value = 24
        return max(1, min(168, value))

    @staticmethod
    def validate_key(raw: str | None) -> str | None:
        """Return a normalized key, None when absent/blank, or raise 422."""

        if raw is None:
            return None
        value = str(raw).strip()
        if not value:
            return None
        if not _KEY_PATTERN.fullmatch(value):
            raise GatewayError(
                "Idempotency-Key must be 1-128 characters using [A-Za-z0-9_.:-]",
                code="validation_error",
                status_code=422,
                details={"field": "Idempotency-Key"},
            )
        return value

    @staticmethod
    def fingerprint(payload: Any) -> str:
        """SHA-256 of canonical JSON; the raw prompt is never persisted."""

        if hasattr(payload, "model_dump"):
            data = payload.model_dump(mode="json")
        elif isinstance(payload, Mapping):
            data = dict(payload)
        else:
            data = payload
        canonical = json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def execute(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        operation: str,
        idempotency_key: str | None,
        payload: Any,
        call: Callable[[], Any],
    ) -> tuple[Any, bool]:
        """Run ``call`` at most once for a key or replay its stored response.

        Returns ``(response, replayed)``. A blank/absent key or a disabled switch
        executes ``call`` directly, preserving the V1-V4 behavior.
        """

        if not self.enabled:
            return call(), False
        key = self.validate_key(idempotency_key)
        if key is None:
            return call(), False
        tenant = str(tenant_id or "").strip()
        if not tenant:
            raise GatewayError(
                "a tenant is required for idempotent submissions",
                code="validation_error",
                status_code=422,
                details={"field": "tenant_id"},
            )
        fingerprint = self.fingerprint(payload)
        started = self._begin(
            tenant=tenant,
            operation=operation,
            key=key,
            fingerprint=fingerprint,
        )
        state = started["state"]
        if state == "conflict":
            self._audit(
                "idempotency.conflict",
                tenant=tenant,
                user_id=user_id,
                trace_id=f"idem_{fingerprint[:16]}",
                detail={"operation": operation},
            )
            self._incr("idempotency.conflict")
            raise GatewayError(
                "idempotency key was already used with a different request",
                code="idempotency_conflict",
                status_code=409,
                details={"operation": operation},
            )
        if state == "in_progress":
            self._incr("idempotency.in_progress")
            raise GatewayError(
                "a request with this idempotency key is still in progress",
                code="idempotency_in_progress",
                status_code=409,
                details={"operation": operation},
            )
        if state == "replay":
            response = started["response"]
            trace_id = (
                str(response.get("trace_id"))
                if isinstance(response, dict) and response.get("trace_id")
                else f"idem_{fingerprint[:16]}"
            )
            self._audit(
                "idempotency.replay",
                tenant=tenant,
                user_id=user_id,
                trace_id=trace_id,
                detail={"operation": operation, "idempotency_key": key},
            )
            self._incr("idempotency.replay")
            return response, True

        claim_created_at = started["claim_created_at"]
        try:
            result = call()
        except BaseException:
            self._abort(
                tenant=tenant,
                operation=operation,
                key=key,
                fingerprint=fingerprint,
                claim_created_at=claim_created_at,
            )
            raise
        task_id = result.get("task_id") if isinstance(result, dict) else None
        self._complete(
            tenant=tenant,
            operation=operation,
            key=key,
            fingerprint=fingerprint,
            claim_created_at=claim_created_at,
            response=result,
            task_id=str(task_id) if task_id is not None else None,
        )
        return result, False

    def _in_progress_timeout_seconds(self) -> int:
        return max(
            1,
            min(
                3600,
                int(
                    getattr(
                        self.settings,
                        "idempotency_in_progress_timeout_seconds",
                        300,
                    )
                    or 300
                ),
            ),
        )

    def _is_stale_claim(self, created_at: Any) -> bool:
        try:
            parsed = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return True
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        threshold = utc_now() - timedelta(seconds=self._in_progress_timeout_seconds())
        return parsed <= threshold

    def _fetch(self, tenant: str, operation: str, key: str) -> dict[str, Any] | None:
        return self.db.fetchone(
            "SELECT * FROM idempotency_record "
            "WHERE tenant_id = ? AND operation = ? AND idempotency_key = ?",
            (tenant, operation, key),
        )

    def _begin(
        self, *, tenant: str, operation: str, key: str, fingerprint: str
    ) -> dict[str, Any]:
        now = iso_now()
        last_error: Exception | None = None
        for _ in range(2):
            row = self._fetch(tenant, operation, key)
            if row is not None:
                if str(row.get("expires_at") or "") <= now:
                    self.db.execute(
                        "DELETE FROM idempotency_record "
                        "WHERE tenant_id = ? AND operation = ? AND idempotency_key = ?",
                        (tenant, operation, key),
                    )
                    row = None
                elif (
                    str(row.get("status") or "") == "in_progress"
                    and self._is_stale_claim(row.get("created_at"))
                ):
                    self.db.execute(
                        "DELETE FROM idempotency_record "
                        "WHERE tenant_id = ? AND operation = ? AND idempotency_key = ? "
                        "AND status = 'in_progress' AND created_at = ?",
                        (tenant, operation, key, row.get("created_at")),
                    )
                    row = None
                else:
                    return self._classify(row, fingerprint)
            if row is None:
                created = iso_now()
                expires = (
                    utc_now() + timedelta(hours=self.ttl_hours())
                ).isoformat(timespec="milliseconds")
                try:
                    self.db.execute(
                        "INSERT INTO idempotency_record "
                        "(tenant_id, operation, idempotency_key, request_fingerprint, "
                        "status, created_at, expires_at) "
                        "VALUES (?, ?, ?, ?, 'in_progress', ?, ?)",
                        (tenant, operation, key, fingerprint, created, expires),
                    )
                except Exception as exc:  # unique race with a concurrent request
                    last_error = exc
                    row = self._fetch(tenant, operation, key)
                    if row is None:
                        raise
                    continue
                return {"state": "new", "claim_created_at": created}
        if last_error is not None:
            raise last_error
        row = self._fetch(tenant, operation, key)
        if row is None:
            raise GatewayError(
                "idempotency record could not be claimed",
                code="idempotency_unavailable",
                status_code=503,
                details={"operation": operation},
            )
        return self._classify(row, fingerprint)

    @staticmethod
    def _classify(row: Mapping[str, Any], fingerprint: str) -> dict[str, Any]:
        if str(row.get("request_fingerprint") or "") != fingerprint:
            return {"state": "conflict"}
        if str(row.get("status") or "") == "completed":
            response = json.loads(row.get("response_json") or "null")
            return {"state": "replay", "response": response}
        return {"state": "in_progress"}

    def _complete(
        self,
        *,
        tenant: str,
        operation: str,
        key: str,
        fingerprint: str,
        claim_created_at: str,
        response: Any,
        task_id: str | None,
    ) -> None:
        self.db.execute(
            "UPDATE idempotency_record SET status = 'completed', "
            "response_json = ?, task_id = ?, completed_at = ? "
            "WHERE tenant_id = ? AND operation = ? AND idempotency_key = ? "
            "AND request_fingerprint = ? AND created_at = ? AND status = 'in_progress'",
            (
                json.dumps(response, ensure_ascii=False, default=str),
                task_id,
                iso_now(),
                tenant,
                operation,
                key,
                fingerprint,
                claim_created_at,
            ),
        )

    def _abort(
        self,
        *,
        tenant: str,
        operation: str,
        key: str,
        fingerprint: str,
        claim_created_at: str,
    ) -> None:
        try:
            self.db.execute(
                "DELETE FROM idempotency_record "
                "WHERE tenant_id = ? AND operation = ? AND idempotency_key = ? "
                "AND request_fingerprint = ? AND created_at = ? AND status = 'in_progress'",
                (tenant, operation, key, fingerprint, claim_created_at),
            )
        except Exception:
            pass

    def _audit(
        self,
        action: str,
        *,
        tenant: str,
        user_id: str | None,
        trace_id: str,
        detail: dict[str, Any],
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant,
                user_id=str(user_id or "unknown"),
                trace_id=trace_id,
                resource_type="idempotency",
                resource_id=action,
                detail=detail,
            )
        except Exception:
            pass

    def _incr(self, name: str) -> None:
        if self.metrics is None:
            return
        try:
            self.metrics.incr(name)
        except Exception:
            pass


__all__ = ["IdempotencyService"]
