from __future__ import annotations

from fastapi import Request

from app.capabilities.governance.security.context import (
    RequestIdentity,
    identity_from_request,
)
from app.domain.errors import GatewayError


def get_container(request: Request):
    return request.app.state.container


def get_identity(request: Request) -> RequestIdentity:
    identity = identity_from_request(request)
    if identity is not None:
        return identity
    container = request.app.state.container
    return RequestIdentity(
        tenant_id=container.settings.default_tenant_id,
        user_id=container.settings.default_user_id,
        role="admin" if not getattr(container.settings, "rbac_enabled", False) else "viewer",
        auth_method="local",
        is_default_local=True,
    )


def require_tenant(request: Request, tenant_id: str) -> RequestIdentity:
    identity = get_identity(request)
    if str(identity.tenant_id) != str(tenant_id):
        raise GatewayError(
            "tenant access forbidden",
            code="tenant_forbidden",
            status_code=403,
            details={"tenant_id": tenant_id},
        )
    return identity
