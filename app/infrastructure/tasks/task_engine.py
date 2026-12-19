from __future__ import annotations

import json
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Callable

from app.domain.ids import iso_now
from app.infrastructure.persistence.database import Database


class TaskRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(
        self,
        *,
        tenant_id: str,
        user_id: str,
        task_type: str,
        status: str = "queued",
        parent_task_id: str | None = None,
        depth: int = 0,
        pipeline_version: str | None = None,
        scope_json: dict[str, Any] | None = None,
        trigger_type: str = "initial",
        idempotency_key: str | None = None,
        video_id: str | None = None,
        input_data: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        from app.domain.ids import new_id

        task_id = task_id or new_id("task")
        now = iso_now()
        self.db.execute(
            """
            INSERT INTO task_run
              (id, tenant_id, user_id, task_type, status, parent_task_id, depth,
               pipeline_version, scope_json, trigger_type, idempotency_key,
               video_id, input_json, output_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                tenant_id,
                user_id,
                task_type,
                status,
                parent_task_id,
                depth,
                pipeline_version,
                json.dumps(scope_json or {}, ensure_ascii=False),
                trigger_type,
                idempotency_key,
                video_id,
                json.dumps(input_data or {}, ensure_ascii=False, default=str),
                "{}",
                now,
            ),
        )
        return self.get(task_id) or {}

    def get(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone("SELECT * FROM task_run WHERE id = ?", (task_id,))
        if not row:
            return None
        row["scope_json"] = json.loads(row.get("scope_json") or "{}")
        row["input_json"] = json.loads(row.get("input_json") or "{}")
        row["output_json"] = json.loads(row.get("output_json") or "{}")
        row["trace_id"] = row["input_json"].get("trace_id")
        return row

    def find_idempotent(
        self, tenant_id: str, task_type: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT * FROM task_run
            WHERE tenant_id = ? AND task_type = ? AND idempotency_key = ?
            """,
            (tenant_id, task_type, idempotency_key),
        )
        return self.get(row["id"]) if row else None

    def children(self, parent_task_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT id FROM task_run WHERE parent_task_id = ? ORDER BY created_at",
            (parent_task_id,),
        )
        return [task for row in rows if (task := self.get(row["id"])) is not None]

    def update(
        self,
        task_id: str,
        *,
        status: str | None = None,
        output: dict[str, Any] | None = None,
        error: str | None = None,
        started: bool = False,
        finished: bool = False,
    ) -> dict[str, Any]:
        fields: list[str] = []
        values: list[Any] = []
        if status is not None:
            fields.append("status = ?")
            values.append(status)
        if output is not None:
            fields.append("output_json = ?")
            values.append(json.dumps(output, ensure_ascii=False, default=str))
        if error is not None:
            fields.append("error = ?")
            values.append(error)
        if started:
            fields.append("started_at = ?")
            values.append(iso_now())
        if finished:
            fields.append("finished_at = ?")
            values.append(iso_now())
        if fields:
            values.append(task_id)
            self.db.execute(
                f"UPDATE task_run SET {', '.join(fields)} WHERE id = ?", values
            )
        return self.get(task_id) or {}

    def recent(self, tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT id FROM task_run WHERE tenant_id = ?
            ORDER BY created_at DESC LIMIT ?
            """,
            (tenant_id, limit),
        )
        return [task for row in rows if (task := self.get(row["id"])) is not None]


class TaskEngine(ABC):
    mode: str = "unknown"

    @abstractmethod
    def submit(self, task_id: str, run: Callable[[], Any]) -> Any:
        raise NotImplementedError


class SynchronousTaskEngine(TaskEngine):
    """V1 execution policy; swap for a queue-backed engine later."""

    mode = "synchronous"

    def submit(self, task_id: str, run: Callable[[], Any]) -> Any:
        return run()


class TaskState(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    POLLING = "polling"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELED = "canceled"


TERMINAL_TASK_STATES = {
    TaskState.SUCCESS.value,
    "succeeded",
    TaskState.PARTIAL.value,
    TaskState.FAILED.value,
    TaskState.TIMEOUT.value,
    TaskState.CANCELED.value,
}
