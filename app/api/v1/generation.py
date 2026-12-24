from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.api.v1.deps import get_container, get_identity
from app.capabilities.generation.orchestration.lifecycle_events import (
    publish_generation_finished,
    publish_generation_submitted,
)
from app.core.contracts import GenerationTaskRequest

router = APIRouter(tags=["generation"])


def _publish_generation_events(container, request, payload, result) -> None:
    identity = get_identity(request)
    event_bus = getattr(container, "event_bus", None)
    publish_generation_submitted(
        event_bus,
        tenant_id=identity.tenant_id,
        request=payload,
        result=result,
        queued=False,
    )
    publish_generation_finished(
        event_bus,
        tenant_id=identity.tenant_id,
        request=payload,
        result=result,
    )


def _execute_generation(container, request: Request, payload: GenerationTaskRequest):
    if payload.async_mode:
        return container.generation_job_service.submit(payload)
    result = container.orchestrator.run_generation(payload)
    identity = get_identity(request)
    telemetry = result.get("provider_telemetry") or {}
    try:
        container.watermark_service.apply_to_response(
            tenant_id=identity.tenant_id,
            task_id=str(result.get("task_id") or ""),
            response=result,
            provider=telemetry.get("provider"),
            model=telemetry.get("model"),
            harness_version=result.get("harness_version"),
            memory_refs=result.get("memory_refs") or [],
        )
    except Exception:
        pass
    _publish_generation_events(container, request, payload, result)
    return result


@router.post(
    "/generation/tasks",
    responses={202: {"description": "Accepted for durable asynchronous generation"}},
)
def create_generation_task(
    payload: GenerationTaskRequest,
    request: Request,
    response: Response,
    container=Depends(get_container),
):
    """Submit a generation task; the raw prompt reaches the vendor verbatim
    unless prompt enhancement is explicitly enabled by the operator.

    An optional Idempotency-Key header replays the first successful response
    (tenant-scoped) within the configured TTL. Without the header this is the
    unchanged V1-V4 synchronous generation path.
    """

    idempotency_key = request.headers.get("Idempotency-Key")
    service = getattr(container, "idempotency_service", None)
    if service is None or idempotency_key is None or not str(idempotency_key).strip():
        result = _execute_generation(container, request, payload)
        if payload.async_mode:
            response.status_code = 202
        return result
    identity = get_identity(request)
    result, replayed = service.execute(
        tenant_id=identity.tenant_id,
        user_id=payload.user_id,
        operation="generation.create",
        idempotency_key=idempotency_key,
        payload=payload,
        call=lambda: _execute_generation(container, request, payload),
    )
    if replayed:
        response.headers["Idempotency-Replayed"] = "true"
    if payload.async_mode:
        response.status_code = 202
    return result
