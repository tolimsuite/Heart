"""V4-1 additive APIs: usage, billing, cost attribution and API key management."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity, require_tenant
from app.application.contracts import ApiKeyCreateRequest
from app.domain.errors import GatewayError

router = APIRouter(tags=["billing", "api_keys"])

_PRIVILEGED_READ = {"owner", "admin", "auditor"}


def _check_user_visibility(identity, user_id: str | None) -> None:
    if user_id and user_id != identity.user_id and identity.role not in _PRIVILEGED_READ:
        raise GatewayError(
            "user visibility forbidden",
            code="forbidden",
            status_code=403,
            details={},
        )


@router.get("/tenants/{tenant_id}/usage")
def tenant_usage(
    tenant_id: str,
    request: Request,
    project_id: str | None = None,
    user_id: str | None = None,
    window: str = "all",
    container=Depends(get_container),
):
    identity = require_tenant(request, tenant_id)
    _check_user_visibility(identity, user_id)
    return container.usage_billing_service.usage(
        tenant_id,
        project_id=project_id,
        user_id=user_id,
        window=window,
    )


@router.get("/tenants/{tenant_id}/billing/summary")
def tenant_billing_summary(
    tenant_id: str,
    request: Request,
    project_id: str | None = None,
    user_id: str | None = None,
    window: str = "month",
    container=Depends(get_container),
):
    identity = require_tenant(request, tenant_id)
    _check_user_visibility(identity, user_id)
    return container.usage_billing_service.billing_summary(
        tenant_id,
        project_id=project_id,
        user_id=user_id,
        window=window,
    )


@router.get("/billing/costs")
def billing_costs(
    request: Request,
    group_by: str = "tenant",
    window: str = "all",
    project_id: str | None = None,
    user_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    _check_user_visibility(identity, user_id)
    return container.usage_billing_service.costs(
        group_by=group_by,
        tenant_id=identity.tenant_id,
        window=window,
        project_id=project_id,
        user_id=user_id,
    )


@router.get("/api-keys")
def list_api_keys(
    request: Request,
    user_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if user_id and user_id != identity.user_id and identity.role not in _PRIVILEGED_READ:
        raise GatewayError(
            "user visibility forbidden", code="forbidden", status_code=403
        )
    return container.api_key_service.list(
        identity.tenant_id, user_id=user_id
    )


@router.post("/api-keys")
def create_api_key(
    payload: ApiKeyCreateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError(
            "tenant access forbidden",
            code="tenant_forbidden",
            status_code=403,
        )
    bound_user = payload.user_id or identity.user_id
    if bound_user != identity.user_id and identity.role not in {"owner", "admin"}:
        raise GatewayError(
            "user visibility forbidden", code="forbidden", status_code=403
        )
    return container.api_key_service.create(
        tenant_id=identity.tenant_id,
        user_id=bound_user,
        role=payload.role,
        name=payload.name,
        scopes=payload.scopes,
        expires_at=payload.expires_at,
        created_by=identity.user_id,
    )


@router.delete("/api-keys/{key_id}")
def delete_api_key(
    key_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    record = container.api_key_service.revoke(
        key_id, tenant_id=identity.tenant_id, actor=identity.user_id
    )
    return {**record, "revoked": True, "deleted": True}


@router.post("/api-keys/{key_id}/rotate")
def rotate_api_key(
    key_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.api_key_service.rotate(
        key_id, tenant_id=identity.tenant_id, actor=identity.user_id
    )
