"""V3-3 decomposition version tree and diff helpers."""

from __future__ import annotations

import json
from typing import Any

from app.domain.errors import NotFoundError


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, type(default)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


class VideoVersionService:
    def __init__(self, db: Any) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Version tree
    # ------------------------------------------------------------------
    def _tasks_for_video(
        self,
        video_id: str,
        tenant_id: str | None = None,
        *,
        requester_user_id: str | None = None,
        privileged: bool = True,
    ) -> list[dict[str, Any]]:
        conditions = ["task_type = 'video_decompose'", "video_id = ?"]
        params: list[Any] = [video_id]
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if not privileged:
            conditions.append("user_id = ?")
            params.append(str(requester_user_id or ""))
        return self.db.fetchall(
            "SELECT * FROM task_run WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at ASC, id ASC",
            params,
        )

    def _node(self, row: dict[str, Any]) -> dict[str, Any]:
        output = _json(row.get("output_json"), {})
        counts = output.get("counts") or {}
        quality = output.get("quality_summary") or {}
        segment_count_row = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM segment WHERE task_id = ?",
            (row["id"],),
        )
        node = {
            "task_id": row["id"],
            "id": row["id"],
            "parent_task_id": row.get("parent_task_id"),
            "depth": row.get("depth", 0),
            "trigger_type": row.get("trigger_type"),
            "pipeline_version": row.get("pipeline_version"),
            "status": row.get("status"),
            "idempotency_key": row.get("idempotency_key"),
            "scope_json": _json(row.get("scope_json"), {}),
            "created_at": row.get("created_at"),
            "finished_at": row.get("finished_at"),
            "run_id": output.get("run_id"),
            "counts": counts if isinstance(counts, dict) else {},
            "segment_count": int((segment_count_row or {}).get("total") or 0),
            "quality_summary": {
                key: quality.get(key)
                for key in (
                    "average_score",
                    "min_score",
                    "max_score",
                    "shot_count",
                    "scene_count",
                )
                if isinstance(quality, dict) and key in quality
            },
            "reused_segment_count": output.get("reused_segment_count"),
            "recomputed_segment_count": output.get("recomputed_segment_count"),
        }
        for key in ("diff_summary", "version_tree"):
            if key in output:
                node[key] = output[key]
        return node

    def version_tree(
        self,
        *,
        video_id: str | None = None,
        task_id: str | None = None,
        tenant_id: str | None = None,
        requester_user_id: str | None = None,
        privileged: bool = True,
    ) -> dict[str, Any]:
        base_task = None
        if task_id:
            base_task = self.db.fetchone(
                "SELECT * FROM task_run WHERE id = ?", (task_id,)
            )
            if not base_task:
                raise NotFoundError(
                    "task not found", details={"task_id": task_id}
                )
            if tenant_id is not None and base_task.get("tenant_id") != tenant_id:
                raise NotFoundError(
                    "task not found", details={"task_id": task_id}
                )
            if not privileged and str(base_task.get("user_id") or "") != str(
                requester_user_id or ""
            ):
                raise NotFoundError(
                    "task not found", details={"task_id": task_id}
                )
            video_id = base_task.get("video_id")
            tenant_id = tenant_id or base_task.get("tenant_id")
        if not video_id:
            raise NotFoundError("video_id or task_id is required")
        rows = self._tasks_for_video(
            video_id,
            tenant_id,
            requester_user_id=requester_user_id,
            privileged=privileged,
        )
        nodes = [self._node(row) for row in rows]
        task_ids = [node["task_id"] for node in nodes]
        edges: list[dict[str, Any]] = []
        if task_ids:
            placeholders = ", ".join("?" for _ in task_ids)
            lineage_rows = self.db.fetchall(
                f"""
                SELECT * FROM lineage
                 WHERE child_type = 'task' AND parent_type = 'task'
                   AND child_id IN ({placeholders})
                 ORDER BY created_at ASC
                """,
                task_ids,
            )
            for row in lineage_rows:
                edges.append(
                    {
                        "parent_task_id": row.get("parent_id"),
                        "child_task_id": row.get("child_id"),
                        "relation": row.get("relation"),
                        "depth": row.get("depth"),
                        "metadata": _json(row.get("metadata_json"), {}),
                    }
                )
        root_ids = [
            node["task_id"]
            for node in nodes
            if not node.get("parent_task_id")
            or node.get("parent_task_id") not in set(task_ids)
        ]
        return {
            "video_id": video_id,
            "root_task_ids": root_ids,
            "task_ids": task_ids,
            "count": len(nodes),
            "nodes": nodes,
            "edges": edges,
            "focused_task_id": task_id,
        }

    # ------------------------------------------------------------------
    # Diff
    # ------------------------------------------------------------------
    @staticmethod
    def _segment_key(row: dict[str, Any]) -> tuple[Any, ...]:
        metadata = _json(row.get("metadata_json"), {})
        scene_index = metadata.get("scene_index")
        shot_index = metadata.get("shot_index")
        if row.get("segment_type") == "scene":
            return ("scene", scene_index)
        if shot_index is not None:
            return ("shot", scene_index, shot_index)
        return (row.get("segment_type"), row.get("id"))

    def _segments_for_task(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT * FROM segment WHERE task_id = ? ORDER BY sequence, created_at",
            (task_id,),
        )
        for row in rows:
            row["metadata"] = _json(row.get("metadata_json"), {})
            row["entities"] = _json(row.get("entities_json"), [])
        return rows

    @staticmethod
    def _task_quality(
        task: dict[str, Any], segments: list[dict[str, Any]]
    ) -> dict[str, Any]:
        output = _json(task.get("output_json"), {})
        summary = output.get("quality_summary") or {}
        if isinstance(summary, dict) and "average_score" in summary:
            return {
                "average_score": summary.get("average_score"),
                "min_score": summary.get("min_score"),
                "max_score": summary.get("max_score"),
                "shot_count": summary.get("shot_count", 0),
            }
        shot_scores = [
            float(row.get("quality_score") or 0.0)
            for row in segments
            if row.get("segment_type") == "shot"
        ]
        return {
            "average_score": (
                round(sum(shot_scores) / len(shot_scores), 4)
                if shot_scores
                else 0.0
            ),
            "min_score": min(shot_scores) if shot_scores else 0.0,
            "max_score": max(shot_scores) if shot_scores else 0.0,
            "shot_count": len(shot_scores),
        }

    def diff(
        self,
        task_id: str,
        other_task_id: str,
        *,
        tenant_id: str | None = None,
        requester_user_id: str | None = None,
        privileged: bool = True,
    ) -> dict[str, Any]:
        base = self.db.fetchone(
            "SELECT * FROM task_run WHERE id = ?", (task_id,)
        )
        target = self.db.fetchone(
            "SELECT * FROM task_run WHERE id = ?", (other_task_id,)
        )
        if not base:
            raise NotFoundError(
                "task not found", details={"task_id": task_id}
            )
        if not target:
            raise NotFoundError(
                "task not found", details={"task_id": other_task_id}
            )
        if tenant_id is not None and (
            base.get("tenant_id") != tenant_id
            or target.get("tenant_id") != tenant_id
        ):
            raise NotFoundError(
                "task not found",
                details={"task_id": task_id, "other_task_id": other_task_id},
            )
        if not privileged and (
            str(base.get("user_id") or "") != str(requester_user_id or "")
            or str(target.get("user_id") or "") != str(requester_user_id or "")
        ):
            raise NotFoundError(
                "task not found",
                details={"task_id": task_id, "other_task_id": other_task_id},
            )
        base_segments = self._segments_for_task(task_id)
        target_segments = self._segments_for_task(other_task_id)
        base_map = {self._segment_key(row): row for row in base_segments}
        target_map = {self._segment_key(row): row for row in target_segments}
        added_keys = sorted(
            (set(target_map) - set(base_map)), key=str
        )
        removed_keys = sorted(
            (set(base_map) - set(target_map)), key=str
        )
        changed: list[dict[str, Any]] = []
        summary_changes: list[dict[str, Any]] = []
        unchanged = 0
        for key in set(base_map) & set(target_map):
            left = base_map[key]
            right = target_map[key]
            delta: dict[str, Any] = {}
            for field in ("summary", "text", "quality_score", "status"):
                if left.get(field) != right.get(field):
                    delta[field] = {
                        "from": left.get(field),
                        "to": right.get(field),
                    }
            if delta:
                changed.append(
                    {
                        "key": str(key),
                        "segment_type": right.get("segment_type"),
                        "scene_index": right.get("metadata", {}).get("scene_index"),
                        "shot_index": right.get("metadata", {}).get("shot_index"),
                        "fields": delta,
                    }
                )
                if "summary" in delta or "text" in delta:
                    summary_changes.append(
                        {
                            "key": str(key),
                            "from_summary": left.get("summary") or left.get("text"),
                            "to_summary": right.get("summary") or right.get("text"),
                        }
                    )
            else:
                unchanged += 1
        base_quality = self._task_quality(base, base_segments)
        target_quality = self._task_quality(target, target_segments)
        try:
            average_delta = round(
                float(target_quality.get("average_score") or 0.0)
                - float(base_quality.get("average_score") or 0.0),
                4,
            )
        except (TypeError, ValueError):
            average_delta = 0.0
        base_output = _json(base.get("output_json"), {})
        target_output = _json(target.get("output_json"), {})
        changed_fields: list[str] = []
        for field, left, right in (
            ("pipeline_version", base.get("pipeline_version"), target.get("pipeline_version")),
            ("trigger_type", base.get("trigger_type"), target.get("trigger_type")),
            ("scope", base_output.get("scope"), target_output.get("scope")),
        ):
            if left != right:
                changed_fields.append(field)
        if added_keys or removed_keys or changed:
            changed_fields.append("segments")
        if average_delta != 0.0:
            changed_fields.append("quality")
        result = {
            "task_id": task_id,
            "other_task_id": other_task_id,
            "base_task_id": task_id,
            "target_task_id": other_task_id,
            "video_id": target.get("video_id") or base.get("video_id"),
            "segments": {
                "base_count": len(base_segments),
                "target_count": len(target_segments),
                "added": [str(key) for key in added_keys],
                "removed": [str(key) for key in removed_keys],
                "changed": changed,
                "unchanged": unchanged,
            },
            "summaries": {
                "added": [
                    {
                        "key": str(key),
                        "summary": target_map[key].get("summary")
                        or target_map[key].get("text"),
                    }
                    for key in added_keys
                ],
                "removed": [
                    {
                        "key": str(key),
                        "summary": base_map[key].get("summary")
                        or base_map[key].get("text"),
                    }
                    for key in removed_keys
                ],
                "changed": summary_changes,
            },
            "quality": {
                "base": base_quality,
                "target": target_quality,
                "average_delta": average_delta,
            },
            "counts": {
                "base": base_output.get("counts") or {},
                "target": target_output.get("counts") or {},
            },
            "changed_fields": changed_fields,
            "equal": not (
                added_keys or removed_keys or changed or changed_fields
            ),
        }
        result["diff_summary"] = {
            "added_segment_count": len(added_keys),
            "removed_segment_count": len(removed_keys),
            "changed_segment_count": len(changed),
            "unchanged_segment_count": unchanged,
            "quality_average_delta": average_delta,
            "changed_fields": changed_fields,
        }
        return result


__all__ = ["VideoVersionService"]
