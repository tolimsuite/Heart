"""V4-2 additive APIs: events, DLQ replay, webhook subscriptions/deliveries, canvas sync."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.application.contracts import WebhookSubscriptionCreateRequest
from app.domain.errors import GatewayError

router = APIRouter(tags=["events", "webhooks", "canvas"])


def _forbidden(message: str = "tenant access forbidden"):
    return GatewayError(message, code="tenant_forbidden", status_code=403)


@router.get("/events")
def list_events(
    request: Request,
    event_type: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.event_bus.list_events(
        identity.tenant_id,
        event_type=event_type,
        task_id=task_id,
        status=status,
        limit=limit,
    )


@router.get("/events/dlq")
def list_event_dlq(
    request: Request,
    status: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.event_bus.list_dlq(
        identity.tenant_id, status=status, limit=limit
    )


@router.post("/events/dlq/{dlq_id}/replay")
def replay_event_dlq(
    dlq_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.event_bus.replay_dlq(
        dlq_id, tenant_id=identity.tenant_id
    )


@router.post("/events/flush")
def flush_events(
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.event_bus.flush(tenant_id=identity.tenant_id)


@router.post("/webhooks/subscriptions")
def create_webhook_subscription(
    payload: WebhookSubscriptionCreateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise _forbidden()
    return container.webhook_service.create_subscription(
        tenant_id=identity.tenant_id,
        url=payload.url,
        event_types=payload.event_types,
        secret_ref=payload.secret_ref,
        status=payload.status,
    )


@router.get("/webhooks/subscriptions")
def list_webhook_subscriptions(
    request: Request,
    status: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.webhook_service.list_subscriptions(
        identity.tenant_id, status=status
    )


@router.delete("/webhooks/subscriptions/{subscription_id}")
def delete_webhook_subscription(
    subscription_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.webhook_service.delete_subscription(
        subscription_id, tenant_id=identity.tenant_id
    )


@router.get("/webhooks/deliveries")
def list_webhook_deliveries(
    request: Request,
    subscription_id: str | None = None,
    event_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.webhook_service.list_deliveries(
        identity.tenant_id,
        subscription_id=subscription_id,
        event_id=event_id,
        status=status,
        limit=limit,
    )


@router.post("/webhooks/deliveries/{delivery_id}/retry")
def retry_webhook_delivery(
    delivery_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.webhook_service.retry_delivery(
        delivery_id, tenant_id=identity.tenant_id
    )


@router.get("/canvas/{canvas_id}/task-status")
def get_canvas_task_status(
    canvas_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.canvas_sync_service.get_task_status(
        identity.tenant_id, canvas_id
    )
