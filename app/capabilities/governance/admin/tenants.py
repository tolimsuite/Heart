from __future__ import annotations

import re
from typing import Any

from app.domain.errors import ConflictError, NotFoundError, ValidationError
from app.domain.ids import iso_now

_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class TenantAdminService:
    """Administrative tenant and member directory with explicit audit records."""

    def __init__(self, db: Any, audit: Any = None) -> None:
        self.db = db
        self.audit = audit

    @staticmethod
    def _clean_text(value: str, *, field: str, maximum: int) -> str:
        clean = str(value or "").strip()
        if not clean:
            raise ValidationError(f"{field} must not be blank", details={"field": field})
        if len(clean) > maximum:
            raise ValidationError(
                f"{field} is too long", details={"field": field, "max_length": maximum}
            )
        return clean

    @staticmethod
    def _tenant_id(value: str) -> str:
        clean = str(value or "").strip()
        if not _TENANT_ID_RE.fullmatch(clean):
            raise ValidationError(
                "invalid tenant_id", details={"field": "tenant_id"}
            )
        return clean

    @staticmethod
    def _user_id(value: str) -> str:
        clean = str(value or "").strip()
        if not _USER_ID_RE.fullmatch(clean):
            raise ValidationError("invalid user_id", details={"field": "user_id"})
        return clean

    @staticmethod
    def _email(value: str | None) -> str | None:
        if value is None:
            return None
        clean = str(value).strip().casefold()
        if clean and (len(clean) > 254 or not _EMAIL_RE.fullmatch(clean)):
            raise ValidationError("invalid email", details={"field": "email"})
        return clean or None

    def _audit(
        self,
        action: str,
        *,
        actor: str,
        tenant_id: str,
        resource_type: str,
        resource_id: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if self.audit is None:
            return
        self.audit.log(
            action,
            tenant_id=tenant_id,
            user_id=actor,
            trace_id=f"admin:{resource_id}",
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail or {},
        )

    def _tenant_row(self, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT id, name, created_at FROM tenant WHERE id = ?", (tenant_id,)
        )
        if row is None:
            raise NotFoundError("tenant not found", details={"tenant_id": tenant_id})
        return dict(row)

    def list_tenants(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        bounded_limit = max(1, min(int(limit or 100), 500))
        bounded_offset = max(0, int(offset or 0))
        total = int(
            (self.db.fetchone("SELECT COUNT(*) AS n FROM tenant") or {}).get("n") or 0
        )
        rows = self.db.fetchall(
            "SELECT t.id, t.name, t.created_at, "
            "(SELECT COUNT(*) FROM user u WHERE u.tenant_id = t.id) AS member_count "
            "FROM tenant t ORDER BY t.created_at ASC, t.id ASC LIMIT ? OFFSET ?",
            (bounded_limit, bounded_offset),
        )
        return {
            "count": len(rows),
            "total": total,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "items": [dict(row) for row in rows],
        }

    def get_tenant(self, tenant_id: str) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        item = self._tenant_row(tenant_id)
        item["member_count"] = int(
            (
                self.db.fetchone(
                    "SELECT COUNT(*) AS n FROM user WHERE tenant_id = ?", (tenant_id,)
                )
                or {}
            ).get("n")
            or 0
        )
        return item

    def create_tenant(self, *, tenant_id: str, name: str, actor: str) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        clean_name = self._clean_text(name, field="name", maximum=200)
        existing = self.db.fetchone("SELECT id FROM tenant WHERE id = ?", (tenant_id,))
        if existing is not None:
            raise ConflictError(
                "tenant already exists", details={"tenant_id": tenant_id}
            )
        now = iso_now()
        self.db.execute(
            "INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)",
            (tenant_id, clean_name, now),
        )
        self._audit(
            "admin.tenant.created",
            actor=actor,
            tenant_id=tenant_id,
            resource_type="tenant",
            resource_id=tenant_id,
            detail={"name": clean_name},
        )
        return self.get_tenant(tenant_id)

    def update_tenant(self, tenant_id: str, *, name: str, actor: str) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        clean_name = self._clean_text(name, field="name", maximum=200)
        before = self._tenant_row(tenant_id)
        self.db.execute(
            "UPDATE tenant SET name = ? WHERE id = ?", (clean_name, tenant_id)
        )
        self._audit(
            "admin.tenant.updated",
            actor=actor,
            tenant_id=tenant_id,
            resource_type="tenant",
            resource_id=tenant_id,
            detail={"before_name": before["name"], "name": clean_name},
        )
        return self.get_tenant(tenant_id)

    def list_members(
        self, tenant_id: str, *, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        self._tenant_row(tenant_id)
        bounded_limit = max(1, min(int(limit or 100), 500))
        bounded_offset = max(0, int(offset or 0))
        total = int(
            (
                self.db.fetchone(
                    "SELECT COUNT(*) AS n FROM user WHERE tenant_id = ?", (tenant_id,)
                )
                or {}
            ).get("n")
            or 0
        )
        rows = self.db.fetchall(
            "SELECT id, tenant_id, name, email, created_at FROM user "
            "WHERE tenant_id = ? ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?",
            (tenant_id, bounded_limit, bounded_offset),
        )
        return {
            "tenant_id": tenant_id,
            "count": len(rows),
            "total": total,
            "limit": bounded_limit,
            "offset": bounded_offset,
            "items": [dict(row) for row in rows],
        }

    def create_member(
        self,
        tenant_id: str,
        *,
        user_id: str,
        name: str,
        email: str | None = None,
        actor: str,
    ) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        user_id = self._user_id(user_id)
        self._tenant_row(tenant_id)
        clean_name = self._clean_text(name, field="name", maximum=200)
        clean_email = self._email(email)
        existing = self.db.fetchone(
            "SELECT id, tenant_id FROM user WHERE id = ?", (user_id,)
        )
        if existing is not None:
            raise ConflictError(
                "user already exists", details={"user_id": user_id}
            )
        now = iso_now()
        self.db.execute(
            "INSERT INTO user (id, tenant_id, name, email, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, tenant_id, clean_name, clean_email, now),
        )
        self._audit(
            "admin.member.created",
            actor=actor,
            tenant_id=tenant_id,
            resource_type="user",
            resource_id=user_id,
            detail={"name": clean_name, "email": clean_email},
        )
        return self._member_row(tenant_id, user_id)

    def _member_row(self, tenant_id: str, user_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT id, tenant_id, name, email, created_at FROM user "
            "WHERE tenant_id = ? AND id = ?",
            (tenant_id, user_id),
        )
        if row is None:
            raise NotFoundError("member not found", details={"user_id": user_id})
        return dict(row)

    def update_member(
        self,
        tenant_id: str,
        user_id: str,
        *,
        name: str | None = None,
        email: str | None = None,
        actor: str,
        update_email: bool = False,
    ) -> dict[str, Any]:
        tenant_id = self._tenant_id(tenant_id)
        self._tenant_row(tenant_id)
        before = self._member_row(tenant_id, user_id)
        changes: dict[str, Any] = {}
        if name is not None:
            changes["name"] = self._clean_text(name, field="name", maximum=200)
        if update_email:
            changes["email"] = self._email(email)
        if not changes:
            return before
        assignments = ", ".join(f"{column} = ?" for column in changes)
        self.db.execute(
            f"UPDATE user SET {assignments} WHERE tenant_id = ? AND id = ?",
            [*changes.values(), tenant_id, user_id],
        )
        self._audit(
            "admin.member.updated",
            actor=actor,
            tenant_id=tenant_id,
            resource_type="user",
            resource_id=user_id,
            detail={"before": before, "changed_fields": sorted(changes)},
        )
        return self._member_row(tenant_id, user_id)
