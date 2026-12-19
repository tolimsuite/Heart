"""V3-2 Harness profile management: list, activate/canary/disable, rollback, compare."""

from __future__ import annotations

from typing import Any, Mapping

from app.capabilities.generation.prompt.harness import (
    HARNESS_SCOPE_TYPES,
    HARNESS_STATUSES,
    HarnessEngine,
    HarnessProfile,
)
from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id


_COMPARE_FIELDS = (
    "provider",
    "model_name",
    "model_version",
    "status",
    "scope_type",
    "tenant_id",
    "user_id",
    "rollout_ratio",
    "capabilities",
    "prompt_template",
    "param_mapping",
    "negative_constraints",
    "sync_rules",
    "retry_policy",
)


class HarnessAdminService:
    def __init__(self, db: Any, engine: HarnessEngine, audit: Any | None = None) -> None:
        self.db = db
        self.engine = engine
        self.audit = audit

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        data = HarnessProfile.from_db_row(row).model_dump()
        data["harness_version"] = data.get("harness_version") or data.get("version")
        return data

    def list_profiles(
        self,
        *,
        product: str | None = None,
        tenant_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if product:
            conditions.append("product = ?")
            params.append(product)
        if tenant_id:
            conditions.append("(tenant_id IS NULL OR tenant_id = ?)")
            params.append(tenant_id)
        else:
            conditions.append("tenant_id IS NULL")
        if status:
            conditions.append("status = ?")
            params.append(str(status).strip().casefold())
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        rows = self.db.fetchall(
            f"""
            SELECT * FROM product_harness_profile
            {where}
            ORDER BY product ASC, created_at DESC, rowid DESC
            """,
            params,
        )
        return [self._public(row) for row in rows]

    def get_profile(
        self, profile_id: str, *, tenant_id: str | None = None
    ) -> dict[str, Any]:
        row = self._load_row(profile_id, tenant_id)
        return self._public(row)

    def _load_row(
        self, profile_id: str, tenant_id: str | None = None
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM product_harness_profile WHERE id = ?", (profile_id,)
        )
        if not row:
            raise NotFoundError(
                "harness profile not found", details={"profile_id": profile_id}
            )
        row_tenant = row.get("tenant_id")
        if row_tenant and tenant_id is not None and row_tenant != tenant_id:
            raise NotFoundError(
                "harness profile not found", details={"profile_id": profile_id}
            )
        if row_tenant and tenant_id is None:
            raise NotFoundError(
                "harness profile not found", details={"profile_id": profile_id}
            )
        return row

    def register_profile(
        self, profile: HarnessProfile | Mapping[str, Any]
    ) -> dict[str, Any]:
        if isinstance(profile, HarnessProfile):
            item = profile
        else:
            data = dict(profile)
            if not data.get("id"):
                data["id"] = new_id("harness")
            if not data.get("created_at"):
                data["created_at"] = iso_now()
            item = HarnessProfile.model_validate(data)
        if item.status not in HARNESS_STATUSES:
            raise ValidationError(
                "invalid harness status", details={"status": item.status}
            )
        if item.scope_type not in HARNESS_SCOPE_TYPES:
            raise ValidationError(
                "invalid harness scope_type", details={"scope_type": item.scope_type}
            )
        if item.scope_type in {"tenant", "user"} and not item.tenant_id:
            raise ValidationError(
                "tenant_id is required for tenant/user scoped harness profiles",
                details={"scope_type": item.scope_type},
            )
        if item.scope_type == "user" and not item.user_id:
            raise ValidationError(
                "user_id is required for user scoped harness profiles"
            )
        item = item.model_copy(
            update={"is_active": item.status == "active"}
        )
        saved = self.engine.save_profile(item)
        return saved.model_dump()

    def set_status(
        self,
        profile_id: str,
        status: str,
        *,
        tenant_id: str | None = None,
        action: str | None = None,
    ) -> dict[str, Any]:
        normalized = (status or "").strip().casefold()
        if normalized not in HARNESS_STATUSES:
            raise ValidationError(
                "invalid harness status", details={"status": status}
            )
        row = self._load_row(profile_id, tenant_id)
        previous_status = str(row.get("status") or "active")
        now = iso_now()
        if normalized == "active":
            self.db.execute(
                """
                UPDATE product_harness_profile
                   SET status = 'deprecated', is_active = 0
                 WHERE product = ?
                   AND id != ?
                   AND status IN ('active', 'canary')
                   AND COALESCE(tenant_id, '') = COALESCE(?, '')
                   AND COALESCE(user_id, '') = COALESCE(?, '')
                   AND COALESCE(scope_type, 'global') = COALESCE(?, 'global')
                """,
                (
                    row.get("product"),
                    profile_id,
                    row.get("tenant_id"),
                    row.get("user_id"),
                    row.get("scope_type") or "global",
                ),
            )
        self.db.execute(
            "UPDATE product_harness_profile SET status = ?, is_active = ? WHERE id = ?",
            (
                normalized,
                1 if normalized == "active" else 0,
                profile_id,
            ),
        )
        updated = self.db.fetchone(
            "SELECT * FROM product_harness_profile WHERE id = ?", (profile_id,)
        )
        public = self._public(updated or row)
        public["previous_status"] = previous_status
        public["updated_at"] = now
        event_action = action or (
            "harness.profile.activated"
            if normalized == "active"
            else "harness.profile.status_changed"
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    event_action,
                    tenant_id=row.get("tenant_id")
                    or tenant_id
                    or "global",
                    user_id="harness-admin",
                    trace_id=str(profile_id),
                    resource_type="harness_profile",
                    resource_id=str(profile_id),
                    status="ok",
                    detail={
                        "profile_id": profile_id,
                        "product": row.get("product"),
                        "version": row.get("version"),
                        "previous_status": previous_status,
                        "status": normalized,
                    },
                )
            except Exception:
                pass
        return public

    def activate(
        self, profile_id: str, *, tenant_id: str | None = None
    ) -> dict[str, Any]:
        return self.set_status(
            profile_id, "active", tenant_id=tenant_id
        )

    def rollback(
        self, profile_id: str, *, tenant_id: str | None = None
    ) -> dict[str, Any]:
        return self.set_status(
            profile_id,
            "active",
            tenant_id=tenant_id,
            action="harness.profile.rollback",
        )

    def _row_for_version(
        self,
        product: str,
        version: str,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            """
            SELECT * FROM product_harness_profile
             WHERE product = ? AND version = ?
             LIMIT 1
            """,
            (product, version),
        )
        if not row:
            raise NotFoundError(
                "harness profile version not found",
                details={"product": product, "version": version},
            )
        row_tenant = row.get("tenant_id")
        if row_tenant and tenant_id is not None and row_tenant != tenant_id:
            raise NotFoundError(
                "harness profile version not found",
                details={"product": product, "version": version},
            )
        if row_tenant and tenant_id is None:
            raise NotFoundError(
                "harness profile version not found",
                details={"product": product, "version": version},
            )
        return row

    def compare(
        self,
        product: str,
        from_version: str,
        to_version: str,
        *,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        left_row = self._row_for_version(product, from_version, tenant_id)
        right_row = self._row_for_version(product, to_version, tenant_id)
        left = self._public(left_row)
        right = self._public(right_row)
        differences: dict[str, dict[str, Any]] = {}
        for field in _COMPARE_FIELDS:
            left_value = left.get(field)
            right_value = right.get(field)
            if left_value != right_value:
                differences[field] = {"from": left_value, "to": right_value}
        return {
            "product": product,
            "from_version": from_version,
            "to_version": to_version,
            "from_profile_id": left.get("id"),
            "to_profile_id": right.get("id"),
            "changed_fields": sorted(differences.keys()),
            "differences": differences,
            "equal": not differences,
        }


__all__ = ["HarnessAdminService"]
