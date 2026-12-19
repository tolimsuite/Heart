from __future__ import annotations

from fastapi import Request

from app.capabilities.governance.security.context import (
    RequestIdentity,
    identity_from_request,
)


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
        role="admin",
        auth_method="local",
        is_default_local=True,
    )
