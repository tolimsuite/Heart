"""V4-2 canvas node status synchronization from task lifecycle events."""

from __future__ import annotations

from typing import Any, Mapping

from app.domain.ids import iso_now, new_id


_TASK_STATUS = {
    "task.created": "pending",
    "task.queued": "pending",
    "task.running": "running",
    "task.succeeded": "succeeded",
    "task.partial": "partial",
    "task.failed": "failed",
    "task.timeout": "failed",
    "task.canceled": "canceled",
}

_SOURCE_EVENTS = {
    "generation.completed",
    "generation.quality_failed",
    "video.decompose.completed",
    "task.created",
    "task.queued",
    "task.running",
    "task.succeeded",
    "task.partial",
    "task.failed",
    "task.timeout",
    "task.canceled",
}


class CanvasSyncService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        event_bus: Any | None = None,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.event_bus = event_bus
        self.audit = audit
        self.metrics = metrics

    def register(self, event_bus: Any | None = None) -> None:
        bus = event_bus or self.event_bus
        if bus is None:
            return
        self.event_bus = bus
        bus.subscribe(sorted(_SOURCE_EVENTS), "canvas_sync", self.handle_event)

    @staticmethod
    def _status_for(event: Mapping[str, Any]) -> str | None:
        event_type = str(event.get("event_type") or "")
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        if event_type in _TASK_STATUS:
            return _TASK_STATUS[event_type]
        if event_type == "generation.completed":
            value = str(payload.get("status") or "succeeded").casefold()
            if value == "succeeded":
                return "succeeded"
            if value == "partial":
                return "partial"
            return "failed"
        if event_type == "generation.quality_failed":
            return "failed"
        if event_type == "video.decompose.completed":
            value = str(payload.get("status") or "succeeded").casefold()
            if value == "failed":
                return "failed"
            if value == "partial":
                return "partial"
            if value in {"queued", "running"}:
                return "pending" if value == "queued" else "running"
            return "succeeded"
        return None

    def handle_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        if not bool(getattr(self.settings, "canvas_sync_enabled", False)):
            return None
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        tenant_id = str(event.get("tenant_id") or "")
        canvas_id = event.get("canvas_id") or payload.get("canvas_id")
        if not tenant_id or not canvas_id:
            return None
        event_type = str(event.get("event_type") or "")
        if event_type not in _SOURCE_EVENTS:
            return None
        status = self._status_for(event)
        if status is None:
            return None
        node_id = str(
            payload.get("node_id")
            or event.get("task_id")
            or event.get("event_id")
        )
        task_id = event.get("task_id") or payload.get("task_id")
        project_id = event.get("project_id") or payload.get("project_id")
        node_type = payload.get("task_type") or (
            "generation" if event_type.startswith("generation") else "video"
        )
        now = iso_now()
        existing = self.db.fetchone(
            "SELECT id FROM canvas_node_status WHERE tenant_id = ? AND canvas_id = ? AND node_id = ?",
            (tenant_id, str(canvas_id), node_id),
        )
        if existing:
            self.db.execute(
                "UPDATE canvas_node_status SET project_id = ?, task_id = ?, node_type = ?, "
                "status = ?, event_type = ?, updated_at = ? WHERE id = ?",
                (
                    project_id,
                    task_id,
                    str(node_type),
                    status,
                    event_type,
                    now,
                    existing["id"],
                ),
            )
            record_id = existing["id"]
        else:
            record_id = new_id("canvasnode")
            self.db.execute(
                """
                INSERT INTO canvas_node_status
                  (id, tenant_id, canvas_id, project_id, node_id, task_id,
                   node_type, status, event_type, updated_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    tenant_id,
                    str(canvas_id),
                    project_id,
                    node_id,
                    task_id,
                    str(node_type),
                    status,
                    event_type,
                    now,
                    now,
                ),
            )
        if self.audit is not None:
            try:
                self.audit.log(
                    "canvas.node.status.updated",
                    tenant_id=tenant_id,
                    user_id=str(event.get("user_id") or "canvas-sync"),
                    trace_id=str(event.get("trace_id") or record_id),
                    resource_type="canvas_node",
                    resource_id=node_id,
                    status="ok",
                    detail={
                        "canvas_id": canvas_id,
                        "node_id": node_id,
                        "task_id": task_id,
                        "status": status,
                        "source_event_type": event_type,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("canvas.node.status.updated", status=status)
            except Exception:
                pass
        node_event = None
        if self.event_bus is not None:
            node_event = self.event_bus.publish(
                "canvas.node.status",
                tenant_id=tenant_id,
                user_id=event.get("user_id"),
                project_id=project_id,
                canvas_id=str(canvas_id),
                task_id=task_id,
                trace_id=event.get("trace_id"),
                payload={
                    "node_id": node_id,
                    "task_id": task_id,
                    "node_type": str(node_type),
                    "node_status": status,
                    "status": status,
                    "project_id": project_id,
                    "canvas_id": canvas_id,
                    "source_event_type": event_type,
                    "source_event_id": event.get("event_id"),
                },
                idempotency_key=f"canvas:{canvas_id}:{node_id}:{event.get('event_id')}:{status}",
                source="canvas-sync",
            )
        return {
            "record_id": record_id,
            "tenant_id": tenant_id,
            "canvas_id": str(canvas_id),
            "project_id": project_id,
            "node_id": node_id,
            "task_id": task_id,
            "node_type": str(node_type),
            "status": status,
            "node_status": status,
            "event_type": event_type,
            "updated_at": now,
            "node_event": node_event,
        }

    def get_task_status(
        self, tenant_id: str, canvas_id: str
    ) -> dict[str, Any]:
        rows = self.db.fetchall(
            "SELECT * FROM canvas_node_status WHERE tenant_id = ? AND canvas_id = ? "
            "ORDER BY updated_at DESC, created_at DESC",
            (tenant_id, canvas_id),
        )
        items = [
            {
                "id": row["id"],
                "tenant_id": row["tenant_id"],
                "canvas_id": row["canvas_id"],
                "project_id": row.get("project_id"),
                "node_id": row["node_id"],
                "task_id": row.get("task_id"),
                "node_type": row.get("node_type"),
                "status": row.get("status"),
                "node_status": row.get("status"),
                "event_type": row.get("event_type"),
                "updated_at": row.get("updated_at"),
                "created_at": row.get("created_at"),
            }
            for row in rows
        ]
        return {
            "tenant_id": tenant_id,
            "canvas_id": canvas_id,
            "count": len(items),
            "items": items,
        }


__all__ = ["CanvasSyncService"]
