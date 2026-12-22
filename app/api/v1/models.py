"""V3-2 optional management/query endpoints (additive, /api/v1 only)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request

from app.api.v1.deps import get_container, get_identity
from app.domain.errors import GatewayError

router = APIRouter(tags=["models"])


@router.get("/models/registry")
def get_model_registry(
    provider: str | None = None,
    status: str | None = None,
    route_key: str | None = None,
    container=Depends(get_container),
):
    registry = container.model_registry
    models = [entry.model_dump() for entry in registry.models]
    if route_key and route_key.strip():
        key = route_key.strip().casefold()
        models = [
            item
            for item in models
            if str(item.get("route_key", "")).strip().casefold() == key
        ]
    if provider:
        key = provider.strip().casefold()
        models = [item for item in models if str(item.get("provider", "")).casefold() == key]
    if status:
        key = status.strip().casefold()
        models = [item for item in models if str(item.get("status", "")).casefold() == key]
    for item in models:
        upstream = item.pop("upstream", None)
        item["relay_ready"] = isinstance(upstream, dict) and bool(
            upstream.get("base_url") or upstream.get("base_url_env")
        )
    return {
        "version": registry.version,
        "source": registry.source,
        "degraded": bool(registry.degraded),
        "degradation_reason": registry.degradation_reason,
        "routing_enabled": bool(container.settings.model_routing_enabled),
        "strategy": container.settings.model_routing_strategy,
        "count": len(models),
        "models": models,
        "items": models,
    }


@router.get("/harness/profiles")
def list_harness_profiles(
    product: str | None = None,
    tenant_id: str | None = None,
    status: str | None = None,
    container=Depends(get_container),
):
    items = container.harness_admin.list_profiles(
        product=product, tenant_id=tenant_id, status=status
    )
    return {"count": len(items), "items": items}


@router.get("/harness/profiles/compare")
def compare_harness_profiles(
    product: str,
    from_version: str | None = None,
    to_version: str | None = None,
    base_version: str | None = None,
    target_version: str | None = None,
    from_alias: str | None = Query(None, alias="from"),
    to_alias: str | None = Query(None, alias="to"),
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    left = from_version or base_version or from_alias
    right = to_version or target_version or to_alias
    if not left or not right:
        from app.domain.errors import ValidationError

        raise ValidationError(
            "from_version and to_version are required",
            details={"required": ["from_version", "to_version"]},
        )
    return container.harness_admin.compare(
        product, left, right, tenant_id=tenant_id
    )


@router.get("/harness/profiles/{profile_id}")
def get_harness_profile(
    profile_id: str,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    return container.harness_admin.get_profile(profile_id, tenant_id=tenant_id)


@router.post("/harness/profiles")
def register_harness_profile(
    request: Request,
    payload: dict[str, Any] = Body(...),
    container=Depends(get_container),
):
    identity = get_identity(request)
    body_tenant = payload.get("tenant_id")
    if body_tenant and str(body_tenant) != identity.tenant_id:
        raise GatewayError(
            "tenant access forbidden",
            code="tenant_forbidden",
            status_code=403,
        )
    if not body_tenant and str(payload.get("scope_type") or "global") in {"tenant", "user"}:
        payload = {**payload, "tenant_id": identity.tenant_id}
    return container.harness_admin.register_profile(payload)


@router.post("/harness/profiles/{profile_id}/activate")
def activate_harness_profile(
    profile_id: str,
    status: str = "active",
    tenant_id: str | None = None,
    payload: dict[str, Any] | None = Body(default=None),
    container=Depends(get_container),
):
    effective_status = status
    effective_tenant = tenant_id
    if isinstance(payload, dict):
        if payload.get("status"):
            effective_status = str(payload.get("status"))
        if payload.get("tenant_id") is not None:
            effective_tenant = str(payload.get("tenant_id"))
    return container.harness_admin.set_status(
        profile_id, effective_status, tenant_id=effective_tenant
    )


@router.post("/harness/profiles/{profile_id}/rollback")
def rollback_harness_profile(
    profile_id: str,
    tenant_id: str | None = None,
    payload: dict[str, Any] | None = Body(default=None),
    container=Depends(get_container),
):
    effective_tenant = tenant_id
    if isinstance(payload, dict) and payload.get("tenant_id") is not None:
        effective_tenant = str(payload.get("tenant_id"))
    return container.harness_admin.rollback(profile_id, tenant_id=effective_tenant)


@router.get("/quota/limits")
def quota_limits(
    request: Request,
    project_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return {
        "tenant_id": identity.tenant_id,
        "project_id": project_id,
        "limits": container.quota_service.limits_for(identity.tenant_id, project_id),
    }


@router.post("/quota/limits")
def set_quota_limits(
    request: Request,
    payload: dict,
    container=Depends(get_container),
):
    identity = get_identity(request)
    project_id = payload.get("project_id")
    return container.quota_service.set_limits(
        tenant_id=identity.tenant_id,
        project_id=project_id,
        max_calls=payload.get("max_calls"),
        max_tokens=payload.get("max_tokens"),
        max_duration_ms=payload.get("max_duration_ms"),
        max_cost_amount=payload.get("max_cost_amount"),
    )


@router.get("/quota/ledger")
def quota_ledger(
    request: Request,
    task_id: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.quota_service.ledger(
        tenant_id=identity.tenant_id,
        task_id=task_id,
        limit=limit,
    )


@router.get("/quota/usage")
def quota_usage(
    request: Request,
    tenant_id: str = "tenant_demo",
    project_id: str | None = None,
    user_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    tenant_id = identity.tenant_id
    if (
        user_id
        and user_id != identity.user_id
        and identity.role not in {"owner", "admin", "auditor"}
    ):
        raise GatewayError(
            "user visibility forbidden", code="forbidden", status_code=403
        )
    state = container.quota_service.usage(
        tenant_id=tenant_id, project_id=project_id, user_id=user_id
    )
    return {
        "tenant_id": tenant_id,
        "project_id": project_id,
        "user_id": user_id,
        **state,
    }
