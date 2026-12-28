"""V3-2 optional management/query endpoints (additive, /api/v1 only)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from app.api.v1.deps import get_container, get_identity
from app.domain.errors import GatewayError, ValidationError

router = APIRouter(tags=["models"])

_DECIMAL_REVISION = re.compile(r"^[0-9]+$")
_NUMERIC_TOKEN = re.compile(
    r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
)


def _etag_for_payload(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return '"' + hashlib.sha256(serialized.encode("utf-8")).hexdigest() + '"'


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    wanted = etag[2:].strip() if etag.startswith("W/") else etag.strip()
    for candidate in if_none_match.split(","):
        token = candidate.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == wanted:
            return True
    return False


def _public_model_payload(entry: Any) -> dict[str, Any]:
    item = entry.model_dump()
    upstream = item.pop("upstream", None)
    item["relay_ready"] = isinstance(upstream, dict) and bool(
        upstream.get("base_url") or upstream.get("base_url_env")
    )
    return item


def _respond_registry(payload: dict[str, Any], request: Request, response: Response):
    etag = _etag_for_payload(payload)
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-cache"
    return payload


def _revision_error(
    message: str, since: str, current_revision: int, reason: str
) -> ValidationError:
    return ValidationError(
        message,
        details={
            "parameter": "since",
            "since": since,
            "registry_revision": current_revision,
            "reason": reason,
        },
    )


@router.get("/models/registry")
def get_model_registry(
    request: Request,
    response: Response,
    provider: str | None = None,
    status: str | None = None,
    route_key: str | None = None,
    since: str | None = None,
    container=Depends(get_container),
):
    registry = container.model_registry
    since_values = request.query_params.getlist("since")
    if len(since_values) > 1:
        raise _revision_error(
            "since must be specified at most once",
            ", ".join(since_values),
            registry.registry_revision(),
            "duplicate_parameter",
        )
    if since is not None:
        conflicts = [
            name
            for name, value in (
                ("provider", provider),
                ("status", status),
                ("route_key", route_key),
            )
            if value is not None and str(value).strip()
        ]
        if conflicts:
            raise GatewayError(
                "since cannot be combined with registry filters",
                code="since_filter_unsupported",
                status_code=422,
                details={"parameter": "since", "conflicts": conflicts},
            )
        raw_since = str(since)
        since_text = raw_since.strip()
        if _DECIMAL_REVISION.fullmatch(since_text):
            current_revision = registry.registry_revision()
            since_revision = int(since_text)
            if since_revision > current_revision:
                raise _revision_error(
                    "since revision is newer than the current registry revision",
                    raw_since,
                    current_revision,
                    "future_revision",
                )
            changes = registry.changes_since_revision(since_revision)
            removed = sorted(
                {
                    str(item.get("route_key") or "")
                    for item in changes
                    if item.get("change_type") == "deleted"
                }
            )
            payload = {
                "registry_version": registry.version,
                "registry_revision": current_revision,
                "since": since_revision,
                "changes": changes,
                "removed": removed,
            }
            return _respond_registry(payload, request, response)
        if _NUMERIC_TOKEN.fullmatch(since_text):
            raise _revision_error(
                "since must be a non-negative decimal integer revision",
                raw_since,
                registry.registry_revision(),
                "invalid_decimal_revision",
            )
        changes = registry.changes_since(since_text) if since_text else None
        if changes is None:
            current = registry.snapshot()
            raise GatewayError(
                "registry version is not known; fetch the full registry",
                code="since_unknown",
                status_code=410,
                details={
                    "parameter": "since",
                    "since": raw_since,
                    "current_version": current.version,
                    "action": "fetch_full_registry",
                },
            )
        snapshot = changes["snapshot"]
        upserts = changes["upserts"]
        removed = changes["removed"]
        payload = {
            "version": snapshot.version,
            "registry_version": snapshot.version,
            "updated_at": snapshot.updated_at,
            "source": snapshot.source,
            "degraded": bool(snapshot.degraded),
            "degradation_reason": snapshot.degradation_reason,
            "routing_enabled": bool(container.settings.model_routing_enabled),
            "strategy": container.settings.model_routing_strategy,
            "since": since_text,
            "mode": "incremental",
            "up_to_date": snapshot.version == since_text,
            "change_count": len(upserts) + len(removed),
            "changes": {
                "upsert": [_public_model_payload(entry) for entry in upserts],
                "removed": list(removed),
            },
        }
        return _respond_registry(payload, request, response)
    entries = list(registry.models)
    if route_key and route_key.strip():
        key = route_key.strip().casefold()
        entries = [
            entry
            for entry in entries
            if str(entry.route_key).strip().casefold() == key
        ]
    if provider:
        key = provider.strip().casefold()
        entries = [entry for entry in entries if str(entry.provider).casefold() == key]
    if status:
        key = status.strip().casefold()
        entries = [entry for entry in entries if str(entry.status).casefold() == key]
    models = [_public_model_payload(entry) for entry in entries]
    payload = {
        "registry_revision": registry.registry_revision(),
        "version": registry.version,
        "registry_version": registry.version,
        "updated_at": registry.updated_at,
        "source": registry.source,
        "degraded": bool(registry.degraded),
        "degradation_reason": registry.degradation_reason,
        "routing_enabled": bool(container.settings.model_routing_enabled),
        "strategy": container.settings.model_routing_strategy,
        "count": len(models),
        "models": models,
        "items": models,
    }
    return _respond_registry(payload, request, response)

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
