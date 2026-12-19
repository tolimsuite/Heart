"""Best-effort event publication helpers for API hooks."""

from __future__ import annotations

from typing import Any, Mapping


def publish_event(
    container: Any,
    event_type: str,
    *,
    tenant_id: str,
    user_id: str | None = None,
    project_id: str | None = None,
    canvas_id: str | None = None,
    task_id: str | None = None,
    trace_id: str | None = None,
    payload: Mapping[str, Any] | None = None,
    source: str = "api",
    idempotency_key: str | None = None,
) -> dict[str, Any] | None:
    bus = getattr(container, "event_bus", None)
    if bus is None:
        return None
    try:
        return bus.publish(
            event_type,
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            task_id=task_id,
            trace_id=trace_id,
            payload=dict(payload or {}),
            source=source,
            idempotency_key=idempotency_key,
        )
    except Exception:
        return None


__all__ = ["publish_event"]
