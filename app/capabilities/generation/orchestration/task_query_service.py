from __future__ import annotations

import json
from typing import Any

from app.domain.errors import NotFoundError
from app.domain.ports import AuditPort, DatabasePort, TaskRepositoryPort


class TaskQueryService:
    """Read-side task queries used by the HTTP API."""

    def __init__(
        self,
        *,
        db: DatabasePort,
        task_repository: TaskRepositoryPort,
        audit: AuditPort,
    ) -> None:
        self.db = db
        self.tasks = task_repository
        self.audit = audit

    def get_task(
        self,
        task_id: str,
        *,
        tenant_id: str | None = None,
        requester_user_id: str | None = None,
        privileged: bool = True,
    ) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if not task:
            raise NotFoundError("task not found", details={"task_id": task_id})
        if tenant_id is not None and task.get("tenant_id") != tenant_id:
            raise NotFoundError("task not found", details={"task_id": task_id})
        if not privileged and str(task.get("user_id") or "") != str(
            requester_user_id or ""
        ):
            raise NotFoundError("task not found", details={"task_id": task_id})

        response: dict[str, Any] = {
            "task_id": task["id"],
            "task_type": task["task_type"],
            "status": task["status"],
            "parent_task_id": task["parent_task_id"],
            "depth": task["depth"],
            "pipeline_version": task["pipeline_version"],
            "trigger_type": task["trigger_type"],
            "idempotency_key": task["idempotency_key"],
            "trace_id": task.get("trace_id"),
            "created_at": task["created_at"],
            "started_at": task["started_at"],
            "finished_at": task["finished_at"],
            "error": task["error"],
            "output": task["output_json"],
        }

        generation = self.db.fetchone(
            "SELECT * FROM generation_task WHERE task_id = ?", (task_id,)
        )
        if generation:
            generation = dict(generation)
            for field in (
                "enhanced_prompt_json",
                "memory_refs_json",
                "quality_result_json",
                "result_json",
                "routing_json",
                "quota_state_json",
                "harness_selection_json",
            ):
                value = generation.pop(field, None)
                generation[field.removesuffix("_json")] = (
                    json.loads(value) if value else {}
                )
            response["generation"] = generation

        response["children"] = [
            {
                "task_id": child["id"],
                "status": child["status"],
                "parent_task_id": child["parent_task_id"],
                "depth": child["depth"],
                "pipeline_version": child["pipeline_version"],
                "trigger_type": child["trigger_type"],
            }
            for child in self.tasks.children(task_id)
        ]
        lineage_rows = self.db.fetchall(
            """
            SELECT * FROM lineage
            WHERE (child_type = 'task' AND child_id = ?)
               OR (parent_type = 'task' AND parent_id = ?)
            ORDER BY created_at
            """,
            (task_id, task_id),
        )
        for row in lineage_rows:
            row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
        response["lineage"] = lineage_rows
        if task["task_type"] == "video_decompose":
            response["segment_count"] = self.db.fetchone(
                "SELECT COUNT(*) AS count FROM segment WHERE task_id = ?", (task_id,)
            )["count"]
        return response

    def get_audit(
        self,
        task_id: str,
        *,
        tenant_id: str | None = None,
        requester_user_id: str | None = None,
        privileged: bool = True,
    ) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if not task:
            raise NotFoundError("task not found", details={"task_id": task_id})
        if tenant_id is not None and task.get("tenant_id") != tenant_id:
            raise NotFoundError("task not found", details={"task_id": task_id})
        if not privileged and str(task.get("user_id") or "") != str(
            requester_user_id or ""
        ):
            raise NotFoundError("task not found", details={"task_id": task_id})
        row = self.db.fetchone(
            """
            SELECT trace_id FROM audit_log
            WHERE resource_id = ? ORDER BY created_at DESC LIMIT 1
            """,
            (task_id,),
        )
        if not row:
            return {"task_id": task_id, "trace_id": None, "events": []}
        trace_id = row["trace_id"]
        return {
            "task_id": task_id,
            "trace_id": trace_id,
            "events": self.audit.list_by_trace(trace_id),
        }
