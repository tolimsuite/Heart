from __future__ import annotations

from typing import Any, Mapping, Sequence


def _quality_payload(result: Mapping[str, Any]) -> dict[str, Any]:
    quality = dict(result.get("quality_result") or {})
    return {
        "quality_decision": quality.get("decision"),
        "quality_score": quality.get("quality_score"),
        "failure_modes": list(quality.get("failure_modes") or []),
    }


def _common(request: Any, result: Mapping[str, Any], tenant_id: str) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "user_id": getattr(request, "user_id", None),
        "project_id": getattr(request, "project_id", None),
        "canvas_id": getattr(request, "canvas_id", None),
        "task_id": result.get("task_id"),
        "trace_id": result.get("trace_id"),
    }


def build_generation_event_record(
    event_type: str,
    *,
    tenant_id: str,
    request: Any,
    result: Mapping[str, Any],
    source: str = "generation",
) -> dict[str, Any]:
    quality = _quality_payload(result)
    payload = {
        "task_type": "generation",
        "status": str(result.get("status") or ""),
        "product": getattr(request, "product", None),
        "retry_count": result.get("retry_count", 0),
        **quality,
    }
    return {
        "event_type": event_type,
        **_common(request, result, tenant_id),
        "payload": payload,
        "source": source,
    }


def _publish(
    event_bus: Any,
    event_types: Sequence[str],
    *,
    request: Any,
    result: Mapping[str, Any],
    tenant_id: str,
    source: str = "generation",
) -> None:
    if event_bus is None:
        return
    for event_type in event_types:
        record = build_generation_event_record(
            event_type,
            tenant_id=tenant_id,
            request=request,
            result=result,
            source=source,
        )
        event_type_value = record.pop("event_type")
        event_bus.publish(event_type_value, **record)


def publish_generation_submitted(
    event_bus: Any,
    *,
    tenant_id: str,
    request: Any,
    result: Mapping[str, Any],
    queued: bool = False,
) -> None:
    _publish(
        event_bus,
        ("task.created", "task.queued" if queued else "task.running"),
        request=request,
        result=result,
        tenant_id=tenant_id,
    )


def publish_generation_running(
    event_bus: Any,
    *,
    tenant_id: str,
    request: Any,
    result: Mapping[str, Any],
) -> None:
    _publish(
        event_bus,
        ("task.running",),
        request=request,
        result=result,
        tenant_id=tenant_id,
    )


def publish_generation_finished(
    event_bus: Any,
    *,
    tenant_id: str,
    request: Any,
    result: Mapping[str, Any],
    announce_running: bool = False,
) -> None:
    status = str(result.get("status") or "")
    outcome = {
        "succeeded": "task.succeeded",
        "partial": "task.partial",
        "timeout": "task.timeout",
    }.get(status, "task.failed")
    events: list[str] = []
    if announce_running:
        events.append("task.running")
    events.extend((outcome, "generation.completed"))
    _publish(
        event_bus,
        events,
        request=request,
        result=result,
        tenant_id=tenant_id,
    )
    quality = dict(result.get("quality_result") or {})
    if status == "failed_quality_gate" or quality.get("decision") == "fail":
        _publish(
            event_bus,
            ("generation.quality_failed",),
            request=request,
            result=result,
            tenant_id=tenant_id,
        )
    if quality.get("human_review_required") or quality.get("decision") in {"fail", "suspect"}:
        if event_bus is None:
            return
        quality_payload = {
            "target_type": "generation",
            "target_id": result.get("task_id"),
            "task_id": result.get("task_id"),
            "decision": quality.get("decision"),
            "failure_modes": list(quality.get("failure_modes") or []),
        }
        event_bus.publish(
            "quality.review.required",
            **_common(request, result, tenant_id),
            payload=quality_payload,
            source="generation",
        )


__all__ = [
    "build_generation_event_record",
    "publish_generation_finished",
    "publish_generation_running",
    "publish_generation_submitted",
]
