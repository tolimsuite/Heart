from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event

router = APIRouter(tags=["providers"])


@router.get("/providers")
def list_providers(container=Depends(get_container)):
    return {"items": container.provider_registry.list_descriptors()}


@router.get("/providers/{provider}/health")
def provider_health(provider: str, container=Depends(get_container)):
    return container.provider_registry.health(provider)


@router.post("/provider-callbacks/{provider}")
def provider_callback(
    provider: str,
    payload: dict[str, Any],
    request: Request,
    container=Depends(get_container),
):
    signature = request.headers.get("X-Provider-Signature")
    result = container.callback_service.handle(provider, payload, signature)
    identity = get_identity(request)
    safe_result = result if isinstance(result, dict) else {}
    publish_event(
        container,
        "provider.callback.received",
        tenant_id=str(safe_result.get("tenant_id") or identity.tenant_id),
        user_id=str(safe_result.get("user_id") or identity.user_id),
        project_id=safe_result.get("project_id"),
        task_id=safe_result.get("task_id"),
        payload={
            "provider": provider,
            "received": True,
            "callback_status": safe_result.get("status"),
            "task_id": safe_result.get("task_id"),
            "task_applied": bool(safe_result.get("task_applied")),
        },
        source="provider-callback",
    )
    return result
