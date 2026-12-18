from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")

    event_id: str
    event_type: str
    event_version: str = "1"
    tenant_id: str
    user_id: str | None = None
    project_id: str | None = None
    canvas_id: str | None = None
    task_id: str | None = None
    trace_id: str | None = None
    timestamp: str
    payload: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None
    source: str = "memory-gateway"


EVENT_TYPES = [
    "task.created",
    "task.queued",
    "task.running",
    "task.succeeded",
    "task.partial",
    "task.failed",
    "task.timeout",
    "task.canceled",
    "generation.completed",
    "generation.quality_failed",
    "video.decompose.completed",
    "video.version_diff.completed",
    "memory.written",
    "memory.quarantined",
    "memory.promoted",
    "memory.revoked",
    "memory.forgotten",
    "dedup.suspected",
    "dedup.reviewed",
    "quality.review.required",
    "quality.reviewed",
    "provider.callback.received",
    "eval.offline.completed",
    "shadow.eval.recorded",
    "canvas.node.status",
]


__all__ = ["EventEnvelope", "EVENT_TYPES"]
