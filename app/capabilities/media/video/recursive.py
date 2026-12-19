"""Helpers that turn a recursive plan into child task definitions / records.

The pipeline itself never creates child tasks.  The root API decides whether
to persist the children by calling ``create_child_task_records`` (or by
inserting the definitions returned from ``plan_children`` itself).
"""

from __future__ import annotations

import json
from typing import Any

from app.core.config.settings import Settings
from app.domain.ids import iso_now, new_id
from app.domain.ports import DatabasePort


DEFAULT_PIPELINE_VERSION = "video-pipeline-v1"
DEFAULT_TASK_TYPE = "video_decompose"


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    if hasattr(value, "model_dump"):
        return dict(value.model_dump())
    return {}


def _scene_index(scope: dict[str, Any]) -> int | None:
    value = scope.get("scene_index")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def plan_children(
    parent_task: dict[str, Any],
    recursive_plan: dict[str, Any],
    pipeline_version: str,
) -> list[dict[str, Any]]:
    """Return child task definitions without inserting ``task_run`` rows.

    Each definition contains ``parent_task_id``, ``depth``, ``scope`` (dict),
    ``scope_json`` (JSON text for ``task_run.scope_json``), ``trigger_type``,
    ``pipeline_version`` and the deterministic ``idempotency_key``.
    """

    version = str(pipeline_version or DEFAULT_PIPELINE_VERSION)
    plan = _as_dict(recursive_plan)
    if not plan.get("should_recurse"):
        return []

    parent_task_id = parent_task.get("id")
    if not parent_task_id:
        raise ValueError("parent_task['id'] is required")
    parent_task_id = str(parent_task_id)
    parent_depth = int(parent_task.get("depth") or 0)
    child_depth = parent_depth + 1
    task_type = str(parent_task.get("task_type") or DEFAULT_TASK_TYPE)
    tenant_id = str(parent_task.get("tenant_id") or "")
    user_id = str(parent_task.get("user_id") or "")
    video_id = parent_task.get("video_id")

    definitions: list[dict[str, Any]] = []
    for raw_scope in plan.get("child_scopes") or []:
        scope = _as_dict(raw_scope)
        scene_index = _scene_index(scope)
        if scene_index is None:
            continue
        scope_type = str(scope.get("scope_type") or "scene").strip().casefold()
        if scope_type not in {"scene", "shot", "segment"}:
            scope_type = "scene"
        shot_index = scope.get("shot_index")
        try:
            shot_index_value = int(shot_index) if shot_index is not None else None
        except (TypeError, ValueError):
            shot_index_value = None
        segment_id = scope.get("segment_id")
        if scope_type == "shot" and shot_index_value is None:
            continue
        if scope_type == "segment" and not segment_id and shot_index_value is None:
            continue
        child_scope: dict[str, Any] = {
            "scope_type": scope_type,
            "scene_index": scene_index,
            "reason": str(scope.get("reason") or ""),
            "summary": str(scope.get("summary") or ""),
            "shot_count": int(scope.get("shot_count") or 0),
            "start_ms": int(scope.get("start_ms") or 0),
            "end_ms": int(scope.get("end_ms") or 0),
        }
        if shot_index_value is not None:
            child_scope["shot_index"] = shot_index_value
        if segment_id:
            child_scope["segment_id"] = str(segment_id)
        if scope_type == "scene":
            idempotency_key = f"{parent_task_id}:scene:{scene_index}"
        elif scope_type == "shot":
            idempotency_key = (
                f"{parent_task_id}:shot:{scene_index}:{shot_index_value}"
            )
        else:
            idempotency_key = (
                f"{parent_task_id}:segment:"
                f"{segment_id or (str(scene_index) + ':' + str(shot_index_value))}"
            )
        definitions.append(
            {
                "parent_task_id": parent_task_id,
                "depth": child_depth,
                "scope": child_scope,
                "scope_json": json.dumps(child_scope, ensure_ascii=False),
                "trigger_type": "recursive",
                "pipeline_version": version,
                "task_type": task_type,
                "tenant_id": tenant_id,
                "user_id": user_id,
                "video_id": video_id,
                "status": "queued",
                "idempotency_key": idempotency_key,
            }
        )
    return definitions


def create_child_task_records(
    db: DatabasePort,
    parent_task: dict[str, Any],
    recursive_plan: dict[str, Any],
    pipeline_version: str | None = None,
    *,
    status: str = "queued",
) -> list[dict[str, Any]]:
    """Insert child ``task_run`` rows idempotently and return the stored rows.

    This function intentionally does not recurse and does not change the
    parent task status.  It is safe for the root API to call after a parent
    pipeline run has succeeded.
    """

    version = (
        pipeline_version
        or parent_task.get("pipeline_version")
        or DEFAULT_PIPELINE_VERSION
    )
    definitions = plan_children(parent_task, recursive_plan, str(version))
    stored: list[dict[str, Any]] = []
    created_at = iso_now()

    for definition in definitions:
        task_id = new_id("task")
        input_json = json.dumps(
            {
                "video_id": definition.get("video_id"),
                "scope": definition["scope"],
                "parent_task_id": definition["parent_task_id"],
                "pipeline_version": definition["pipeline_version"],
            },
            ensure_ascii=False,
        )
        db.execute(
            """
            INSERT OR IGNORE INTO task_run
              (id, tenant_id, user_id, task_type, status, parent_task_id, depth,
               pipeline_version, scope_json, trigger_type, idempotency_key,
               video_id, input_json, output_json, error, created_at,
               started_at, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', NULL, ?,
                    NULL, NULL)
            """,
            (
                task_id,
                definition["tenant_id"],
                definition["user_id"],
                definition["task_type"],
                status,
                definition["parent_task_id"],
                definition["depth"],
                definition["pipeline_version"],
                definition["scope_json"],
                definition["trigger_type"],
                definition["idempotency_key"],
                definition.get("video_id"),
                input_json,
                created_at,
            ),
        )
        row = db.fetchone(
            """
            SELECT * FROM task_run
             WHERE tenant_id = ? AND task_type = ? AND idempotency_key = ?
             LIMIT 1
            """,
            (
                definition["tenant_id"],
                definition["task_type"],
                definition["idempotency_key"],
            ),
        )
        if row is not None:
            stored.append(row)
    return stored


class RecursiveTaskPlanner:
    """Object-oriented facade around the recursive planning helpers."""

    def __init__(self, db: DatabasePort, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings

    def plan_children(
        self,
        parent_task: dict[str, Any],
        recursive_plan: dict[str, Any],
        pipeline_version: str | None = None,
    ) -> list[dict[str, Any]]:
        version = (
            pipeline_version
            or parent_task.get("pipeline_version")
            or DEFAULT_PIPELINE_VERSION
        )
        if self.settings is not None:
            parent_task = {
                "tenant_id": self.settings.default_tenant_id,
                "user_id": self.settings.default_user_id,
                **parent_task,
            }
        return plan_children(parent_task, recursive_plan, str(version))

    def create_child_task_records(
        self,
        parent_task: dict[str, Any],
        recursive_plan: dict[str, Any],
        pipeline_version: str | None = None,
    ) -> list[dict[str, Any]]:
        if self.settings is not None:
            parent_task = {
                "tenant_id": self.settings.default_tenant_id,
                "user_id": self.settings.default_user_id,
                **parent_task,
            }
        return create_child_task_records(
            self.db,
            parent_task,
            recursive_plan,
            pipeline_version,
        )


__all__ = [
    "DEFAULT_PIPELINE_VERSION",
    "RecursiveTaskPlanner",
    "create_child_task_records",
    "plan_children",
]
