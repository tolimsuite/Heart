"""V4-3 data deletion rights and retention policy service."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id

_SELECTOR_KEYS = ("memory_id", "video_id", "task_id", "user_id", "project_id")


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, type(default)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _in_clause(values: list[str]) -> str:
    return ", ".join("?" for _ in values)


class ComplianceDeletionService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        vector_store: Any | None = None,
        object_store: Any | None = None,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.vector_store = vector_store
        self.object_store = object_store
        self.audit = audit
        self.metrics = metrics

    def _delete_objects(
        self, uris: list[str], *, failures: list[dict[str, str]] | None = None
    ) -> int:
        if self.object_store is None:
            return 0
        deleted = 0
        for uri in uris:
            if not uri or not str(uri).strip():
                continue
            try:
                if self.object_store.delete(str(uri)):
                    deleted += 1
                else:
                    try:
                        still_exists = self.object_store.exists(str(uri))
                    except Exception:
                        still_exists = False
                    if still_exists and failures is not None:
                        failures.append({"uri": str(uri), "error": "object_still_exists"})
            except Exception as exc:
                if failures is not None:
                    failures.append(
                        {"uri": str(uri), "error": f"{type(exc).__name__}:{str(exc)[:160]}"}
                    )
                continue
        return deleted


    def _purge_task_archives(
        self,
        tenant_id: str,
        *,
        all_task_ids: list[str],
        video_ids: list[str],
        failures: list[dict[str, str]] | None = None,
    ) -> int:
        if not all_task_ids:
            return 0
        placeholders = _in_clause(all_task_ids)
        rows = self.db.fetchall(
            "SELECT id, archive_uri FROM storage_archive WHERE tenant_id = ? AND "
            f"((source_table = 'task_run' AND source_id IN ({placeholders})) OR "
            f"(source_table = 'generation_task' AND source_id IN ({placeholders})))",
            [tenant_id, *all_task_ids, *all_task_ids],
        )
        if not rows:
            return 0
        uris = [str(row.get("archive_uri") or "") for row in rows]
        deleted = self._delete_objects(uris, failures=failures)
        ids = [str(row["id"]) for row in rows]
        self.db.execute(
            f"DELETE FROM storage_archive WHERE id IN ({_in_clause(ids)})", ids
        )
        return deleted

    def _public_request(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "request_id": row["id"],
            "tenant_id": row["tenant_id"],
            "requested_by": row.get("requested_by"),
            "scope": _json(row.get("scope_json"), {}),
            "mode": row.get("mode"),
            "status": row.get("status"),
            "result": _json(row.get("result_json"), {}),
            "created_at": row.get("created_at"),
            "completed_at": row.get("completed_at"),
        }

    def get_request(self, request_id: str, *, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM compliance_deletion_request WHERE id = ? AND tenant_id = ?",
            (request_id, tenant_id),
        )
        if not row:
            raise NotFoundError(
                "deletion request not found", details={"request_id": request_id}
            )
        return self._public_request(row)

    def _assert_explicit_targets(self, tenant_id: str, scope: Mapping[str, Any]) -> None:
        if scope.get("memory_id"):
            mid = str(scope["memory_id"])
            row = self.db.fetchone(
                "SELECT tenant_id FROM memory_item WHERE id = ?", (mid,)
            )
            if row is None:
                row = self.db.fetchone(
                    "SELECT tenant_id FROM memory_candidate WHERE id = ?", (mid,)
                )
            if row is None or row.get("tenant_id") != tenant_id:
                raise NotFoundError("memory not found", details={"memory_id": mid})
        if scope.get("video_id"):
            vid = str(scope["video_id"])
            row = self.db.fetchone(
                "SELECT tenant_id FROM video_source WHERE id = ?", (vid,)
            )
            if row is None or row.get("tenant_id") != tenant_id:
                raise NotFoundError("video not found", details={"video_id": vid})
        if scope.get("task_id"):
            tid = str(scope["task_id"])
            row = self.db.fetchone(
                "SELECT tenant_id FROM task_run WHERE id = ?", (tid,)
            )
            if row is None or row.get("tenant_id") != tenant_id:
                raise NotFoundError("task not found", details={"task_id": tid})

    def _collect(
        self, tenant_id: str, scope: Mapping[str, Any]
    ) -> dict[str, set[str]]:
        memory_ids: set[str] = set()
        candidate_ids: set[str] = set()
        task_ids: set[str] = set()
        video_ids: set[str] = set()
        if scope.get("memory_id"):
            mid = str(scope["memory_id"])
            if self.db.fetchone("SELECT id FROM memory_item WHERE id = ? AND tenant_id = ?", (mid, tenant_id)):
                memory_ids.add(mid)
            elif self.db.fetchone("SELECT id FROM memory_candidate WHERE id = ? AND tenant_id = ?", (mid, tenant_id)):
                candidate_ids.add(mid)
        if scope.get("video_id"):
            video_ids.add(str(scope["video_id"]))
            for row in self.db.fetchall(
                "SELECT id FROM task_run WHERE tenant_id = ? AND video_id = ?",
                (tenant_id, str(scope["video_id"])),
            ):
                task_ids.add(str(row["id"]))
        if scope.get("task_id"):
            task_ids.add(str(scope["task_id"]))
        if scope.get("user_id"):
            uid = str(scope["user_id"])
            for row in self.db.fetchall(
                "SELECT id FROM memory_item WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, uid),
            ):
                memory_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                "SELECT id FROM memory_candidate WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, uid),
            ):
                candidate_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                "SELECT id FROM task_run WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, uid),
            ):
                task_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                "SELECT id FROM video_source WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, uid),
            ):
                video_ids.add(str(row["id"]))
        if scope.get("project_id"):
            pid = str(scope["project_id"])
            for row in self.db.fetchall(
                "SELECT id FROM memory_item WHERE tenant_id = ? AND project_id = ?",
                (tenant_id, pid),
            ):
                memory_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                "SELECT id FROM memory_candidate WHERE tenant_id = ? AND project_id = ?",
                (tenant_id, pid),
            ):
                candidate_ids.add(str(row["id"]))
            try:
                for row in self.db.fetchall(
                    "SELECT task_id FROM generation_task WHERE tenant_id = ? AND project_id = ?",
                    (tenant_id, pid),
                ):
                    task_ids.add(str(row["task_id"]))
            except Exception:
                pass
            for row in self.db.fetchall(
                "SELECT id FROM video_source WHERE tenant_id = ? AND metadata_json LIKE ?",
                (tenant_id, f"%{pid}%"),
            ):
                video_ids.add(str(row["id"]))
        task_ids_list = sorted(task_ids)
        if task_ids_list:
            placeholders = _in_clause(task_ids_list)
            for row in self.db.fetchall(
                f"SELECT id FROM memory_item WHERE tenant_id = ? AND "
                f"(source_id IN ({placeholders}) OR metadata_json LIKE ?)",
                [tenant_id, *task_ids_list, f'%"{task_ids_list[0]}"%'],
            ):
                memory_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                f"SELECT id FROM memory_candidate WHERE tenant_id = ? AND source_id IN ({placeholders})",
                [tenant_id, *task_ids_list],
            ):
                candidate_ids.add(str(row["id"]))
        for vid in sorted(video_ids):
            for row in self.db.fetchall(
                "SELECT id FROM memory_item WHERE tenant_id = ? AND metadata_json LIKE ?",
                (tenant_id, f"%{vid}%"),
            ):
                memory_ids.add(str(row["id"]))
            for row in self.db.fetchall(
                "SELECT id FROM memory_candidate WHERE tenant_id = ? AND metadata_json LIKE ?",
                (tenant_id, f"%{vid}%"),
            ):
                candidate_ids.add(str(row["id"]))
        return {
            "memory_ids": memory_ids,
            "candidate_ids": candidate_ids,
            "task_ids": task_ids,
            "video_ids": video_ids,
        }

    def _soft_or_hard_memories(
        self,
        tenant_id: str,
        memory_ids: list[str],
        candidate_ids: list[str],
        *,
        hard: bool,
        now: str,
    ) -> dict[str, int]:
        counts = {"memories": 0, "candidates": 0, "vectors": 0}
        if memory_ids:
            placeholders = _in_clause(memory_ids)
            counts["memories"] = len(memory_ids)
            if self.vector_store is not None:
                for mid in memory_ids:
                    try:
                        self.vector_store.delete(mid)
                        counts["vectors"] += 1
                    except Exception:
                        pass
            else:
                self.db.execute(
                    f"DELETE FROM vector_index WHERE id IN ({placeholders})", memory_ids
                )
                counts["vectors"] = len(memory_ids)
            self.db.execute(
                f"DELETE FROM vector_index WHERE id IN ({placeholders})", memory_ids
            )
        if candidate_ids:
            counts["candidates"] = len(candidate_ids)
            placeholders = _in_clause(candidate_ids)
            if hard:
                self.db.execute(
                    f"DELETE FROM memory_candidate WHERE tenant_id = ? AND id IN ({placeholders})",
                    [tenant_id, *candidate_ids],
                )
            else:
                self.db.execute(
                    f"UPDATE memory_candidate SET status = 'rejected', updated_at = ? "
                    f"WHERE tenant_id = ? AND id IN ({placeholders})",
                    [now, tenant_id, *candidate_ids],
                )
        if memory_ids:
            placeholders = _in_clause(memory_ids)
            if hard:
                self.db.execute(
                    f"DELETE FROM dedup_relation WHERE tenant_id = ? AND "
                    f"(source_id IN ({placeholders}) OR candidate_id IN ({placeholders}))",
                    [tenant_id, *memory_ids, *memory_ids],
                )
                self.db.execute(
                    f"DELETE FROM memory_item WHERE tenant_id = ? AND id IN ({placeholders})",
                    [tenant_id, *memory_ids],
                )
            else:
                try:
                    self.db.execute(
                        f"UPDATE memory_item SET status = 'forgotten', ttl_at = ?, updated_at = ? "
                        f"WHERE tenant_id = ? AND id IN ({placeholders})",
                        [now, now, tenant_id, *memory_ids],
                    )
                except Exception:
                    self.db.execute(
                        f"UPDATE memory_item SET status = 'forgotten', ttl_at = ? "
                        f"WHERE tenant_id = ? AND id IN ({placeholders})",
                        [now, tenant_id, *memory_ids],
                    )
            # Keep minimal lineage audit placeholder, remove metadata.
            try:
                self.db.execute(
                    f"UPDATE lineage SET metadata_json = '{{}}' WHERE tenant_id = ? AND "
                    f"((child_type = 'memory' AND child_id IN ({placeholders})) OR "
                    f"(parent_type = 'memory' AND parent_id IN ({placeholders})))",
                    [tenant_id, *memory_ids, *memory_ids],
                )
            except Exception:
                pass
        return counts

    def _delete_related(
        self,
        tenant_id: str,
        *,
        task_ids: list[str],
        video_ids: list[str],
        hard: bool,
        now: str,
        failures: list[dict[str, str]] | None = None,
    ) -> dict[str, int]:
        counts = {
            "tasks": 0,
            "videos": 0,
            "segments": 0,
            "artifacts": 0,
            "generation_tasks": 0,
            "events": 0,
        }
        task_clause_ids: list[str] = list(task_ids)
        if video_ids and not task_clause_ids:
            for row in self.db.fetchall(
                f"SELECT id FROM task_run WHERE tenant_id = ? AND video_id IN ({_in_clause(video_ids)})",
                [tenant_id, *video_ids],
            ):
                task_clause_ids.append(str(row["id"]))
        if task_clause_ids:
            tp = _in_clause(task_clause_ids)
            counts["tasks"] = len(task_clause_ids)
            counts["events"] = int(
                (self.db.fetchone(
                    f"SELECT COUNT(*) AS n FROM event_store WHERE tenant_id = ? AND task_id IN ({tp})",
                    [tenant_id, *task_clause_ids],
                ) or {}).get("n") or 0
            )
            if hard:
                counts["generation_tasks"] = int(
                    (self.db.fetchone(
                        f"SELECT COUNT(*) AS n FROM generation_task WHERE tenant_id = ? AND task_id IN ({tp})",
                        [tenant_id, *task_clause_ids],
                    ) or {}).get("n") or 0
                )
                for table in (
                    "generation_task",
                    "prompt_enhancement_run",
                    "quality_evaluation",
                    "video_decomposition",
                    "memory_write_event",
                ):
                    try:
                        if table == "generation_task":
                            self.db.execute(
                                f"DELETE FROM generation_task WHERE tenant_id = ? AND task_id IN ({tp})",
                                [tenant_id, *task_clause_ids],
                            )
                        else:
                            self.db.execute(
                                f"DELETE FROM {table} WHERE tenant_id = ? AND task_id IN ({tp})",
                                [tenant_id, *task_clause_ids],
                            )
                    except Exception:
                        pass
                self.db.execute(
                    f"UPDATE event_store SET payload_json = '{{}}' WHERE tenant_id = ? AND task_id IN ({tp})",
                    [tenant_id, *task_clause_ids],
                )
                self.db.execute(
                    f"DELETE FROM task_run WHERE tenant_id = ? AND id IN ({tp})",
                    [tenant_id, *task_clause_ids],
                )
            else:
                self.db.execute(
                    f"UPDATE task_run SET status = 'deleted', error = 'deletion_request', "
                    f"input_json = '{{}}', output_json = '{{}}' WHERE tenant_id = ? AND id IN ({tp})",
                    [tenant_id, *task_clause_ids],
                )
                try:
                    self.db.execute(
                        f"UPDATE generation_task SET raw_prompt = '[deleted]', "
                        f"enhanced_prompt_json = '{{}}', memory_refs_json = '[]', "
                        f"quality_result_json = '{{}}' WHERE tenant_id = ? AND task_id IN ({tp})",
                        [tenant_id, *task_clause_ids],
                    )
                except Exception:
                    pass
        if video_ids:
            vp = _in_clause(video_ids)
            counts["videos"] = len(video_ids)
            if hard:
                self.db.execute(
                    f"DELETE FROM video_source WHERE tenant_id = ? AND id IN ({vp})",
                    [tenant_id, *video_ids],
                )
            else:
                self.db.execute(
                    f"UPDATE video_source SET status = 'deleted', metadata_json = '{{}}' "
                    f"WHERE tenant_id = ? AND id IN ({vp})",
                    [tenant_id, *video_ids],
                )
        all_task_ids = list(dict.fromkeys(task_clause_ids))
        conditions: list[str] = []
        params: list[Any] = [tenant_id]
        if all_task_ids:
            conditions.append(f"task_id IN ({_in_clause(all_task_ids)})")
            params.extend(all_task_ids)
        if video_ids:
            conditions.append(f"video_id IN ({_in_clause(video_ids)})")
            params.extend(video_ids)
        if conditions:
            where = " OR ".join(conditions)
            counts["segments"] = int(
                (self.db.fetchone(
                    f"SELECT COUNT(*) AS n FROM segment WHERE tenant_id = ? AND ({where})",
                    params,
                ) or {}).get("n") or 0
            )
            counts["artifacts"] = int(
                (self.db.fetchone(
                    f"SELECT COUNT(*) AS n FROM artifact WHERE tenant_id = ? AND ({where})",
                    params,
                ) or {}).get("n") or 0
            )
            if hard:
                artifact_rows = self.db.fetchall(
                    f"SELECT uri FROM artifact WHERE tenant_id = ? AND ({where})",
                    params,
                )
                artifact_uris = [str(item.get("uri") or "") for item in artifact_rows]
                self.db.execute(
                    f"DELETE FROM artifact WHERE tenant_id = ? AND ({where})", params
                )
                self.db.execute(
                    f"DELETE FROM segment WHERE tenant_id = ? AND ({where})", params
                )
                counts["artifact_objects_deleted"] = self._delete_objects(
                    artifact_uris, failures=failures
                )
                counts["archived_objects_deleted"] = self._purge_task_archives(
                    tenant_id, all_task_ids=task_ids, video_ids=video_ids, failures=failures
                )
            else:
                self.db.execute(
                    f"UPDATE artifact SET uri = 'deleted://redacted', metadata_json = '{{}}' "
                    f"WHERE tenant_id = ? AND ({where})",
                    params,
                )
                self.db.execute(
                    f"UPDATE segment SET text = '', summary = '', asr_text = '', "
                    f"ocr_text = '', entities_json = '[]', metadata_json = '{{}}' "
                    f"WHERE tenant_id = ? AND ({where})",
                    params,
                )
        return counts

    def create_deletion_request(
        self,
        *,
        tenant_id: str,
        requested_by: str,
        scope: Mapping[str, Any] | None = None,
        mode: str = "soft",
        reason: str | None = None,
    ) -> dict[str, Any]:
        if not bool(getattr(self.settings, "deletion_request_enabled", True)):
            raise ValidationError("deletion requests are disabled")
        normalized_mode = str(mode or "soft").strip().casefold()
        if normalized_mode not in {"soft", "hard"}:
            raise ValidationError("mode must be soft or hard")
        raw_scope = dict(scope or {})
        selectors = {
            key: str(raw_scope[key]).strip()
            for key in _SELECTOR_KEYS
            if raw_scope.get(key) is not None and str(raw_scope[key]).strip()
        }
        if not selectors:
            raise ValidationError(
                "at least one deletion selector is required",
                details={"selectors": list(_SELECTOR_KEYS)},
            )
        self._assert_explicit_targets(tenant_id, selectors)
        collected = self._collect(tenant_id, selectors)
        now = iso_now()
        hard = normalized_mode == "hard"
        counts = self._soft_or_hard_memories(
            tenant_id,
            sorted(collected["memory_ids"]),
            sorted(collected["candidate_ids"]),
            hard=hard,
            now=now,
        )
        object_failures: list[dict[str, str]] = []
        counts.update(
            self._delete_related(
                tenant_id,
                task_ids=sorted(collected["task_ids"]),
                video_ids=sorted(collected["video_ids"]),
                hard=hard,
                now=now,
                failures=object_failures,
            )
        )
        request_id = new_id("delreq")
        status_value = "partial_failed" if object_failures else "completed"
        result_payload = {
            "counts": counts,
            "reason": reason,
            "object_delete_failures": object_failures,
            "proof": {
                "request_id": request_id,
                "mode": normalized_mode,
                "selectors": selectors,
                "object_failures": len(object_failures),
                "completed_at": now,
            },
        }
        self.db.execute(
            """
            INSERT INTO compliance_deletion_request
              (id, tenant_id, requested_by, scope_json, mode, status,
               result_json, created_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                request_id,
                tenant_id,
                requested_by,
                json.dumps(selectors, ensure_ascii=False),
                normalized_mode,
                status_value,
                json.dumps(result_payload, ensure_ascii=False),
                now,
                now if not object_failures else None,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "compliance.deletion.completed",
                    tenant_id=tenant_id,
                    user_id=requested_by,
                    trace_id=request_id,
                    resource_type="compliance_deletion_request",
                    resource_id=request_id,
                    status="ok",
                    detail={
                        "request_id": request_id,
                        "mode": normalized_mode,
                        "selectors": selectors,
                        "counts": counts,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("compliance.deletion.completed", mode=normalized_mode)
            except Exception:
                pass
        return self.get_request(request_id, tenant_id=tenant_id)


    def retry_deletion_request(
        self,
        request_id: str,
        *,
        tenant_id: str,
        requested_by: str = "compliance-retry",
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM compliance_deletion_request WHERE id = ? AND tenant_id = ?",
            (request_id, tenant_id),
        )
        if row is None:
            raise NotFoundError(
                "deletion request not found", details={"request_id": request_id}
            )
        try:
            result_payload = json.loads(row.get("result_json") or "{}")
        except (TypeError, ValueError):
            result_payload = {}
        previous = list(result_payload.get("object_delete_failures") or [])
        remaining: list[dict[str, str]] = []
        deleted = self._delete_objects(
            [str(item.get("uri") or "") for item in previous if isinstance(item, dict)],
            failures=remaining,
        )
        result_payload["object_delete_failures"] = remaining
        counts = dict(result_payload.get("counts") or {})
        counts["retried_objects_deleted"] = int(counts.get("retried_objects_deleted") or 0) + deleted
        result_payload["counts"] = counts
        now = iso_now()
        status_value = "partial_failed" if remaining else "completed"
        proof = dict(result_payload.get("proof") or {})
        proof["object_failures"] = len(remaining)
        proof["retried_at"] = now
        proof["completed_at"] = now if not remaining else None
        result_payload["proof"] = proof
        self.db.execute(
            "UPDATE compliance_deletion_request SET status = ?, result_json = ?, completed_at = ? WHERE id = ?",
            (
                status_value,
                json.dumps(result_payload, ensure_ascii=False),
                now if not remaining else None,
                request_id,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "compliance.deletion.retried",
                    tenant_id=tenant_id,
                    user_id=requested_by,
                    trace_id=request_id,
                    resource_type="compliance_deletion_request",
                    resource_id=request_id,
                    status="ok" if not remaining else "warning",
                    detail={
                        "retried": len(previous),
                        "deleted": deleted,
                        "remaining_failures": len(remaining),
                    },
                )
            except Exception:
                pass
        return self.get_request(request_id, tenant_id=tenant_id)

    def run_retention(
        self,
        *,
        tenant_id: str,
        days: int | None = None,
        dry_run: bool = True,
        requested_by: str = "retention-runner",
    ) -> dict[str, Any]:
        if not bool(getattr(self.settings, "data_retention_enabled", False)):
            return {
                "enabled": False,
                "dry_run": bool(dry_run),
                "days": int(days or getattr(self.settings, "data_retention_days", 90)),
                "counts": {},
                "executed": False,
                "message": "data_retention_disabled",
            }
        effective_days = max(1, int(days or getattr(self.settings, "data_retention_days", 90)))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=effective_days)).isoformat()
        now = iso_now()
        memories = self.db.fetchall(
            "SELECT id FROM memory_item WHERE tenant_id = ? AND "
            "(created_at < ? OR (ttl_at IS NOT NULL AND ttl_at < ?))",
            (tenant_id, cutoff, now),
        )
        candidates = self.db.fetchall(
            "SELECT id FROM memory_candidate WHERE tenant_id = ? AND created_at < ?",
            (tenant_id, cutoff),
        )
        tasks = self.db.fetchall(
            "SELECT id FROM task_run WHERE tenant_id = ? AND created_at < ?",
            (tenant_id, cutoff),
        )
        audits = self.db.fetchall(
            "SELECT id FROM audit_log WHERE tenant_id = ? AND created_at < ?",
            (tenant_id, cutoff),
        )
        events = self.db.fetchall(
            "SELECT id FROM event_store WHERE tenant_id = ? AND created_at < ?",
            (tenant_id, cutoff),
        )
        counts = {
            "memories": len(memories),
            "candidates": len(candidates),
            "tasks": len(tasks),
            "audit_logs": len(audits),
            "events": len(events),
        }
        executed = not bool(dry_run)
        if executed:
            if memories:
                ids = [str(row["id"]) for row in memories]
                self.db.execute(
                    f"UPDATE memory_item SET status = 'forgotten', ttl_at = ?, updated_at = ? "
                    f"WHERE tenant_id = ? AND id IN ({_in_clause(ids)})",
                    [now, now, tenant_id, *ids],
                )
            if candidates:
                ids = [str(row["id"]) for row in candidates]
                self.db.execute(
                    f"UPDATE memory_candidate SET status = 'expired', updated_at = ? "
                    f"WHERE tenant_id = ? AND id IN ({_in_clause(ids)})",
                    [now, tenant_id, *ids],
                )
            if tasks:
                ids = [str(row["id"]) for row in tasks]
                self.db.execute(
                    f"UPDATE task_run SET status = 'expired' "
                    f"WHERE tenant_id = ? AND id IN ({_in_clause(ids)})",
                    [tenant_id, *ids],
                )
            if audits:
                ids = [str(row["id"]) for row in audits]
                self.db.execute(
                    f"DELETE FROM audit_log WHERE tenant_id = ? AND id IN ({_in_clause(ids)})",
                    [tenant_id, *ids],
                )
            if events:
                ids = [str(row["id"]) for row in events]
                self.db.execute(
                    f"DELETE FROM event_store WHERE tenant_id = ? AND id IN ({_in_clause(ids)})",
                    [tenant_id, *ids],
                )
        run_id = new_id("retention")
        self.db.execute(
            """
            INSERT INTO data_retention_run
              (id, tenant_id, days, dry_run, status, counts_json, requested_by, created_at)
            VALUES (?, ?, ?, ?, 'completed', ?, ?, ?)
            """,
            (
                run_id,
                tenant_id,
                effective_days,
                1 if dry_run else 0,
                json.dumps(counts, ensure_ascii=False),
                requested_by,
                now,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "compliance.retention.run",
                    tenant_id=tenant_id,
                    user_id=requested_by,
                    trace_id=run_id,
                    resource_type="data_retention_run",
                    resource_id=run_id,
                    status="ok",
                    detail={
                        "run_id": run_id,
                        "days": effective_days,
                        "dry_run": bool(dry_run),
                        "executed": executed,
                        "counts": counts,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("compliance.retention.run", dry_run=str(bool(dry_run)).lower())
            except Exception:
                pass
        return {
            "enabled": True,
            "run_id": run_id,
            "id": run_id,
            "tenant_id": tenant_id,
            "dry_run": bool(dry_run),
            "days": effective_days,
            "cutoff": cutoff,
            "counts": counts,
            "executed": executed,
        }


__all__ = ["ComplianceDeletionService"]
