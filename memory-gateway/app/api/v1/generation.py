from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event
from app.application.contracts import GenerationTaskRequest

router = APIRouter(tags=["generation"])


def _publish_generation_events(container, request, payload, result) -> None:
    identity = get_identity(request)
    task_id = result.get("task_id")
    trace_id = result.get("trace_id")
    quality = result.get("quality_result") or {}
    status = str(result.get("status") or "")
    payload_base = {
        "task_type": "generation",
        "status": status,
        "product": payload.product,
        "quality_decision": quality.get("decision"),
        "quality_score": quality.get("quality_score"),
        "failure_modes": list(quality.get("failure_modes") or []),
        "retry_count": result.get("retry_count", 0),
    }
    common = dict(
        tenant_id=identity.tenant_id,
        user_id=payload.user_id,
        project_id=payload.project_id,
        canvas_id=payload.canvas_id,
        task_id=task_id,
        trace_id=trace_id,
    )
    for event_type in ("task.created", "task.running"):
        publish_event(container, event_type, payload=payload_base, source="generation", **common)
    outcome = {
        "succeeded": "task.succeeded",
        "partial": "task.partial",
        "timeout": "task.timeout",
    }.get(status, "task.failed")
    publish_event(container, outcome, payload=payload_base, source="generation", **common)
    publish_event(container, "generation.completed", payload=payload_base, source="generation", **common)
    if status == "failed_quality_gate" or quality.get("decision") == "fail":
        publish_event(
            container,
            "generation.quality_failed",
            payload=payload_base,
            source="generation",
            **common,
        )
    if quality.get("human_review_required") or quality.get("decision") in {"fail", "suspect"}:
        publish_event(
            container,
            "quality.review.required",
            payload={
                "target_type": "generation",
                "target_id": task_id,
                "task_id": task_id,
                "decision": quality.get("decision"),
                "failure_modes": list(quality.get("failure_modes") or []),
            },
            source="generation",
            **common,
        )


def _execute_generation(container, request: Request, payload: GenerationTaskRequest):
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


@router.post("/generation/tasks")
def create_generation_task(
    payload: GenerationTaskRequest,
    request: Request,
    response: Response,
    container=Depends(get_container),
):
    """Submit a generation task; the raw prompt never reaches a provider.

    An optional Idempotency-Key header replays the first successful response
    (tenant-scoped) within the configured TTL. Without the header this is the
    unchanged V1-V4 synchronous generation path.
    """

    idempotency_key = request.headers.get("Idempotency-Key")
    service = getattr(container, "idempotency_service", None)
    if service is None or idempotency_key is None or not str(idempotency_key).strip():
        return _execute_generation(container, request, payload)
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
    return result
