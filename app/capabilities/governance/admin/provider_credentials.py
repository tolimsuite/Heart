from __future__ import annotations

import os
import re
from typing import Any

from app.domain.errors import GatewayError, NotFoundError, ValidationError
from app.domain.ids import iso_now

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,127}$")
_PROVIDER_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_ENV_REFERENCE_RE = re.compile(r"^env:([A-Z][A-Z0-9_]{1,127})$")
_VAULT_REFERENCE_RE = re.compile(r"^vault:[A-Za-z0-9_./-]+(?:#[A-Za-z0-9_-]+)?$")


class ProviderCredentialResolver:
    """Resolve provider API keys from write-only KMS references at call time."""

    def __init__(self, db: Any, kms: Any) -> None:
        self.db = db
        self.kms = kms

    def resolve(self, env_name: str) -> str | None:
        name = str(env_name or "").strip()
        if not name:
            return None
        try:
            row = self.db.fetchone(
                "SELECT secret_reference FROM provider_credential "
                "WHERE env_name = ? AND status = 'active'",
                (name,),
            )
        except Exception:
            row = None
        if row is None:
            value = os.getenv(name)
            return value if value else None
        reference = str(row.get("secret_reference") or "")
        try:
            result = self.kms.get_secret(reference)
        except Exception:
            return None
        if result.get("degraded") or result.get("value") is None:
            return None
        value = str(result.get("value") or "")
        return value if value else None


class ProviderCredentialService:
    """Admin-managed provider credential references; raw secret values are never stored."""

    def __init__(self, db: Any, kms: Any, audit: Any = None) -> None:
        self.db = db
        self.kms = kms
        self.audit = audit

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        reference = str(row.get("secret_reference") or "")
        source = reference.split(":", 1)[0] if ":" in reference else "unknown"
        return {
            "env_name": row.get("env_name"),
            "provider": row.get("provider"),
            "status": row.get("status"),
            "source": source,
            "version": int(row.get("version") or 0),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
            "updated_by": row.get("updated_by"),
            "rotated_at": row.get("rotated_at"),
            "rotated": bool(row.get("rotated_at")),
        }

    def list_credentials(self, provider: str | None = None) -> dict[str, Any]:
        sql = (
            "SELECT env_name, provider, secret_reference, status, version, "
            "created_at, updated_at, updated_by, rotated_at FROM provider_credential"
        )
        params: list[Any] = []
        if provider:
            sql += " WHERE provider = ?"
            params.append(str(provider).strip().casefold())
        sql += " ORDER BY env_name ASC"
        rows = self.db.fetchall(sql, params)
        return {"count": len(rows), "items": [self._public(dict(row)) for row in rows]}

    def _validate_reference(self, reference: str) -> str:
        clean = str(reference or "").strip()
        if clean.startswith("env:"):
            if not _ENV_REFERENCE_RE.fullmatch(clean):
                raise ValidationError(
                    "invalid env credential reference",
                    details={"expected": "env:UPPER_SNAKE_CASE_NAME"},
                )
        elif clean.startswith("vault:"):
            if not _VAULT_REFERENCE_RE.fullmatch(clean) or ".." in clean:
                raise ValidationError(
                    "invalid vault credential reference",
                    details={"expected": "vault:path[#field]"},
                )
            status = self.kms.status()
            if status.get("effective") != "vault":
                raise GatewayError(
                    "vault KMS is not active",
                    code="credential_reference_unavailable",
                    status_code=422,
                    details={"reason": str(status.get("reason") or "vault_not_active")},
                )
        else:
            raise ValidationError(
                "credential must be an env: or vault: reference",
                details={"accepted_prefixes": ["env:", "vault:"]},
            )
        try:
            resolved = self.kms.get_secret(clean)
        except Exception as exc:
            raise GatewayError(
                "credential reference cannot be resolved",
                code="credential_unresolvable",
                status_code=422,
                details={"reason": type(exc).__name__},
            ) from exc
        if resolved.get("degraded") or not str(resolved.get("value") or ""):
            raise GatewayError(
                "credential reference cannot be resolved",
                code="credential_unresolvable",
                status_code=422,
                details={"reason": str(resolved.get("reason") or "value_missing")},
            )
        return clean

    def upsert_credential(
        self,
        env_name: str,
        *,
        provider: str,
        secret_reference: str,
        actor: str,
    ) -> dict[str, Any]:
        name = str(env_name or "").strip()
        if not _ENV_NAME_RE.fullmatch(name):
            raise ValidationError("invalid env_name", details={"field": "env_name"})
        provider_name = str(provider or "").strip().casefold()
        if not _PROVIDER_RE.fullmatch(provider_name):
            raise ValidationError("invalid provider", details={"field": "provider"})
        reference = self._validate_reference(secret_reference)
        existing = self.db.fetchone(
            "SELECT version, created_at FROM provider_credential WHERE env_name = ?",
            (name,),
        )
        now = iso_now()
        version = (int(existing.get("version") or 0) + 1) if existing else 1
        rotated_at = now if existing else None
        if existing:
            self.db.execute(
                "UPDATE provider_credential SET provider = ?, secret_reference = ?, "
                "status = 'active', version = ?, updated_at = ?, updated_by = ?, "
                "rotated_at = ? WHERE env_name = ?",
                (provider_name, reference, version, now, actor, rotated_at, name),
            )
        else:
            self.db.execute(
                "INSERT INTO provider_credential "
                "(env_name, provider, secret_reference, status, version, created_at, "
                "updated_at, updated_by, rotated_at) VALUES (?, ?, ?, 'active', ?, ?, ?, ?, NULL)",
                (name, provider_name, reference, version, now, now, actor),
            )
        if self.audit is not None:
            self.audit.log(
                "admin.provider_credential.updated",
                tenant_id="platform",
                user_id=actor,
                trace_id="admin:" + name,
                resource_type="provider_credential",
                resource_id=name,
                detail={
                    "provider": provider_name,
                    "version": version,
                    "rotated": existing is not None,
                },
            )
        row = self.db.fetchone(
            "SELECT env_name, provider, secret_reference, status, version, "
            "created_at, updated_at, updated_by, rotated_at "
            "FROM provider_credential WHERE env_name = ?",
            (name,),
        )
        return self._public(dict(row))

    def remove_credential(self, env_name: str, *, actor: str) -> dict[str, Any]:
        name = str(env_name or "").strip()
        existing = self.db.fetchone(
            "SELECT env_name, provider, version FROM provider_credential WHERE env_name = ?",
            (name,),
        )
        if existing is None:
            raise NotFoundError(
                "provider credential not found", details={"env_name": name}
            )
        self.db.execute("DELETE FROM provider_credential WHERE env_name = ?", (name,))
        if self.audit is not None:
            self.audit.log(
                "admin.provider_credential.removed",
                tenant_id="platform",
                user_id=actor,
                trace_id="admin:" + name,
                resource_type="provider_credential",
                resource_id=name,
                detail={
                    "provider": existing.get("provider"),
                    "version": int(existing.get("version") or 0),
                },
            )
        return {"env_name": name, "removed": True}
