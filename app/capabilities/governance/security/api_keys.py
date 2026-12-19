"""V4-1 API key lifecycle: hashed at rest, prefix only in listings."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
from datetime import datetime, timezone
from typing import Any, Mapping

from app.capabilities.governance.security.kms import KmsError
from app.capabilities.governance.security.rbac import ROLES
from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id, sha256_text


class KmsAdapter:
    """Optional KMS adapter; local/env/vault, never blocks startup."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.requested = str(getattr(settings, "kms_backend", "local") or "local").strip().casefold()
        self.backend = "local"
        self.degraded = False
        self.degradation_reason: str | None = None
        self.pepper: str | None = None
        self.strict = bool(getattr(settings, "kms_strict_mode", False))
        if self.requested == "env":
            pepper = os.getenv("MEMORY_GATEWAY_API_KEY_PEPPER") or os.getenv(
                "API_KEY_PEPPER"
            )
            if pepper:
                self.backend = "env"
                self.pepper = pepper
            else:
                self.degraded = True
                self.degradation_reason = "missing_pepper:env"
        elif self.requested == "vault":
            url = getattr(settings, "kms_vault_url", None)
            token = getattr(settings, "kms_vault_token", None)
            if not url or not token:
                self.degraded = True
                self.degradation_reason = "missing_credentials:vault"
            elif importlib.util.find_spec("hvac") is None:
                self.degraded = True
                self.degradation_reason = "missing_dependency:hvac"
            else:
                # Optional backend integration is intentionally not allowed to
                # block startup; without an explicit vault provider interface
                # we fall back to local hashing with an explicit degraded flag.
                self.degraded = True
                self.degradation_reason = "vault_adapter_unavailable"
        elif self.requested != "local":
            self.degraded = True
            self.degradation_reason = f"unsupported_kms_backend:{self.requested}"

    def hash_key(self, raw_key: str) -> str:
        if self.strict and self.degraded:
            raise KmsError(
                f"kms_fail_closed:{self.degradation_reason or 'unavailable'}"
            )
        material = raw_key
        if self.pepper:
            material = f"{self.pepper}:{raw_key}"
        return sha256_text(material)

    def status(self) -> dict[str, Any]:
        return {
            "requested": self.requested,
            "effective": self.backend,
            "degraded": self.degraded,
            "reason": self.degradation_reason,
        }


class ApiKeyService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.kms = KmsAdapter(settings)

    @staticmethod
    def _scopes(row: Mapping[str, Any]) -> list[str]:
        raw = row.get("scopes_json")
        try:
            parsed = json.loads(raw or "[]")
        except (TypeError, ValueError):
            parsed = []
        return [str(item) for item in parsed] if isinstance(parsed, list) else []

    def _public(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "key_id": row["id"],
            "tenant_id": row["tenant_id"],
            "user_id": row["user_id"],
            "name": row.get("name") or "",
            "role": row.get("role") or "viewer",
            "scopes": self._scopes(row),
            "key_prefix": row.get("key_prefix"),
            "status": row.get("status"),
            "expires_at": row.get("expires_at"),
            "last_used_at": row.get("last_used_at"),
            "rotated_from": row.get("rotated_from"),
            "revoked_at": row.get("revoked_at"),
            "created_at": row.get("created_at"),
        }

    def _audit(self, action: str, *, tenant_id: str, user_id: str, key_id: str, detail: Mapping[str, Any] | None = None) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=key_id,
                resource_type="api_key",
                resource_id=key_id,
                status="ok",
                detail={"key_id": key_id, **dict(detail or {})},
            )
        except Exception:
            pass

    def create(
        self,
        *,
        tenant_id: str,
        user_id: str,
        role: str = "viewer",
        name: str = "",
        scopes: list[str] | None = None,
        expires_at: str | None = None,
        created_by: str | None = None,
        rotated_from: str | None = None,
    ) -> dict[str, Any]:
        normalized_role = str(role or "viewer").strip().casefold()
        if normalized_role not in ROLES:
            raise ValidationError(
                "invalid api key role",
                details={"allowed": list(ROLES)},
            )
        if not str(tenant_id or "").strip() or not str(user_id or "").strip():
            raise ValidationError("tenant_id and user_id are required for api key")
        if expires_at:
            try:
                parsed = str(expires_at).replace("Z", "+00:00")
                expiry = datetime.fromisoformat(parsed)
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                if expiry <= datetime.now(timezone.utc):
                    raise ValueError("expired")
            except ValueError:
                raise ValidationError(
                    "expires_at must be a future ISO timestamp",
                    details={"expires_at": expires_at},
                )
        raw_key = "mgw_" + secrets.token_urlsafe(32)
        key_id = new_id("key")
        try:
            key_hash = self.kms.hash_key(raw_key)
        except KmsError as exc:
            raise ValidationError(
                "key hashing backend unavailable", details={"reason": str(exc)}
            )
        key_prefix = raw_key[:14]
        now = iso_now()
        scope_list = [str(item) for item in (scopes or []) if str(item).strip()]
        self.db.execute(
            """
            INSERT INTO api_key
              (id, tenant_id, user_id, name, role, scopes_json, key_prefix,
               key_hash, status, expires_at, last_used_at, rotated_from,
               revoked_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, NULL, ?, NULL, ?)
            """,
            (
                key_id,
                tenant_id,
                user_id,
                name or "",
                normalized_role,
                json.dumps(scope_list, ensure_ascii=False),
                key_prefix,
                key_hash,
                expires_at,
                rotated_from,
                now,
            ),
        )
        row = self.db.fetchone("SELECT * FROM api_key WHERE id = ?", (key_id,))
        record = self._public(row or {})
        # Plaintext is only ever returned once on creation, never stored/logged.
        record["api_key"] = raw_key
        record["key"] = raw_key
        self._audit(
            "api_key.created",
            tenant_id=tenant_id,
            user_id=created_by or user_id,
            key_id=key_id,
            detail={
                "tenant_id": tenant_id,
                "user_id": user_id,
                "role": normalized_role,
                "prefix": key_prefix,
            },
        )
        if self.metrics is not None:
            try:
                self.metrics.incr("api_key.created")
            except Exception:
                pass
        return record

    def list(
        self, tenant_id: str, *, user_id: str | None = None
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if user_id:
            conditions.append("user_id = ?")
            params.append(user_id)
        rows = self.db.fetchall(
            "SELECT * FROM api_key WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC",
            params,
        )
        items = [self._public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def authenticate(self, raw_key: str | None) -> dict[str, Any] | None:
        if not raw_key:
            return None
        try:
            key_hash = self.kms.hash_key(raw_key)
        except KmsError:
            return None
        row = self.db.fetchone(
            "SELECT * FROM api_key WHERE key_hash = ?", (key_hash,)
        )
        if not row:
            return None
        if str(row.get("status") or "") != "active":
            return None
        expires_at = row.get("expires_at")
        if expires_at:
            try:
                expiry = datetime.fromisoformat(
                    str(expires_at).replace("Z", "+00:00")
                )
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                if expiry <= datetime.now(timezone.utc):
                    return None
            except ValueError:
                return None
        now = iso_now()
        self.db.execute(
            "UPDATE api_key SET last_used_at = ? WHERE id = ?", (now, row["id"])
        )
        row = dict(row)
        row["last_used_at"] = now
        return self._public(row)

    def _row(self, key_id: str, tenant_id: str | None) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM api_key WHERE id = ?", (key_id,))
        if not row:
            raise NotFoundError("api key not found", details={"key_id": key_id})
        if tenant_id is not None and row.get("tenant_id") != tenant_id:
            raise NotFoundError("api key not found", details={"key_id": key_id})
        return dict(row)

    def revoke(
        self,
        key_id: str,
        *,
        tenant_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        row = self._row(key_id, tenant_id)
        if row.get("status") != "revoked":
            now = iso_now()
            self.db.execute(
                "UPDATE api_key SET status = 'revoked', revoked_at = ? WHERE id = ?",
                (now, key_id),
            )
            row = dict(self.db.fetchone("SELECT * FROM api_key WHERE id = ?", (key_id,)) or row)
            self._audit(
                "api_key.revoked",
                tenant_id=str(row["tenant_id"]),
                user_id=actor or "api-key-admin",
                key_id=key_id,
                detail={"key_id": key_id, "status": "revoked"},
            )
            if self.metrics is not None:
                try:
                    self.metrics.incr("api_key.revoked")
                except Exception:
                    pass
        return self._public(row)

    def rotate(
        self,
        key_id: str,
        *,
        tenant_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        row = self._row(key_id, tenant_id)
        if row.get("status") == "revoked" and row.get("rotated_from") is None:
            # A revoked key may still be rotated by explicitly creating a
            # replacement; status of the new key is active.
            pass
        self.revoke(key_id, tenant_id=tenant_id, actor=actor)
        created = self.create(
            tenant_id=str(row["tenant_id"]),
            user_id=str(row["user_id"]),
            role=str(row.get("role") or "viewer"),
            name=str(row.get("name") or ""),
            scopes=self._scopes(row),
            expires_at=row.get("expires_at"),
            created_by=actor,
            rotated_from=key_id,
        )
        self._audit(
            "api_key.rotated",
            tenant_id=str(row["tenant_id"]),
            user_id=actor or "api-key-admin",
            key_id=created["id"],
            detail={"previous_key_id": key_id, "new_key_id": created["id"]},
        )
        return created


__all__ = ["ApiKeyService", "KmsAdapter"]
