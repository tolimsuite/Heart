"""V4-4 versioned policy endpoints (tenant + RBAC)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.application.contracts import (
    PolicyActivateRequest,
    PolicyRollbackRequest,
    PolicyValidateRequest,
)
from app.domain.errors import GatewayError

router = APIRouter(tags=["policies"])


def _tenant_for_policy(identity, payload) -> str:
    global_scope = str(getattr(payload, "scope", "") or "").casefold() == "global" or str(getattr(payload, "tenant_id", "") or "") == "__global__"
    if global_scope:
        if identity.role not in {"owner", "admin"}:
            raise GatewayError("global policy changes require admin", code="forbidden", status_code=403)
        return "__global__"
    if getattr(payload, "tenant_id", None) and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    return identity.tenant_id


@router.get("/policies")
def list_policies(
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.policy_engine.list_policies(identity.tenant_id)


@router.get("/policies/{name}")
def get_policy(
    name: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.policy_engine.get_policy(
        name, identity.tenant_id, include_versions=True
    )


@router.post("/policies/{name}/validate")
def validate_policy(
    name: str,
    payload: PolicyValidateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    validation = container.policy_engine.validate_policy(
        name,
        payload.config,
        version=payload.version,
        tenant_id=identity.tenant_id,
    )
    result = dict(validation)
    if payload.config is not None:
        result["dry_run"] = container.policy_engine.dry_run(
            name,
            identity.tenant_id,
            config=payload.config,
            version=payload.version,
            context=payload.context,
        )
        result["valid"] = bool(result["dry_run"].get("valid"))
        result["errors"] = result["dry_run"].get("validation_errors") or []
    return result


@router.post("/policies/{name}/activate")
def activate_policy(
    name: str,
    payload: PolicyActivateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    tenant_key = _tenant_for_policy(identity, payload)
    return container.policy_engine.activate(
        name,
        tenant_key,
        version=payload.version,
        config=payload.config,
        actor=identity.user_id,
        reason=payload.reason,
        scope="global" if tenant_key == "__global__" else None,
        dry_run=payload.dry_run,
        force=payload.force,
    )


@router.post("/policies/{name}/rollback")
def rollback_policy(
    name: str,
    payload: PolicyRollbackRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    tenant_key = _tenant_for_policy(identity, payload)
    return container.policy_engine.rollback(
        name,
        tenant_key,
        version=payload.version,
        actor=identity.user_id,
        reason=payload.reason,
        scope="global" if tenant_key == "__global__" else None,
        force=payload.force,
    )
