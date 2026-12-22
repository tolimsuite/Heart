from __future__ import annotations

from typing import Any


def has_cross_user_access(identity: Any) -> bool:
    if bool(getattr(identity, "is_default_local", False)):
        return True
    role = str(getattr(identity, "role", "") or "").strip().casefold()
    return role in {"admin", "service"}


def can_access_owned_resource(
    identity: Any,
    *,
    tenant_id: Any,
    owner_user_id: Any,
) -> bool:
    if str(tenant_id or "") != str(getattr(identity, "tenant_id", "") or ""):
        return False
    if has_cross_user_access(identity):
        return True
    return str(owner_user_id or "") == str(getattr(identity, "user_id", "") or "")


__all__ = ["can_access_owned_resource", "has_cross_user_access"]
