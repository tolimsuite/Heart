"""V3-4 human review decisions with feedback into samples, quality, memory and failure stats."""

from __future__ import annotations

import json
from typing import Any, Mapping

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, type(default)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


_ALLOWED = {
    "quality_evaluation": {"pass", "fail", "suspect", "override", "keep"},
    "dedup_relation": {"keep", "duplicate", "unique", "pass", "fail"},
    "memory_candidate": {"promote", "reject", "keep", "pass", "fail"},
}


class ReviewDecisionService:
    def __init__(
        self,
        db: Any,
        memory_service: Any | None = None,
        failure_mode_library: Any | None = None,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.memory_service = memory_service
        self.failure_mode_library = failure_mode_library
        self.audit = audit
        self.metrics = metrics

    def _load_item(
        self, tenant_id: str, kind: str, item_id: str
    ) -> dict[str, Any]:
        table = {
            "quality_evaluation": "quality_evaluation",
            "dedup_relation": "dedup_relation",
            "memory_candidate": "memory_candidate",
        }.get(kind)
        if table is None:
            raise ValidationError(
                "unsupported review kind", details={"kind": kind}
            )
        row = self.db.fetchone(
            f"SELECT * FROM {table} WHERE id = ? AND tenant_id = ?",
            (item_id, tenant_id),
        )
        if not row:
            raise NotFoundError(
                "review item not found",
                details={"kind": kind, "item_id": item_id},
            )
        return row

    @staticmethod
    def _feedback_name(kind: str, decision: str) -> str:
        value = decision.casefold()
        if kind == "dedup_relation":
            return "rejected" if value in {"duplicate", "fail"} else "adopted"
        if kind == "memory_candidate":
            if value in {"reject", "fail"}:
                return "rejected"
            return "adopted"
        if value in {"fail", "reject"}:
            return "rejected"
        if value in {"suspect", "override", "corrected"}:
            return "corrected"
        return "adopted"

    def _record_failure_modes(
        self,
        tenant_id: str,
        failure_modes: list[str],
        review_action_id: str,
        now: str,
    ) -> list[str]:
        recorded: list[str] = []
        for mode in failure_modes:
            text = str(mode).strip()
            if not text:
                continue
            retry_action = None
            if self.failure_mode_library is not None:
                try:
                    retry_action = self.failure_mode_library.action_for(text)
                except Exception:
                    retry_action = None
            existing = self.db.fetchone(
                "SELECT id, hit_count FROM failure_mode_stat "
                "WHERE tenant_id = ? AND failure_mode = ?",
                (tenant_id, text),
            )
            if existing:
                self.db.execute(
                    "UPDATE failure_mode_stat SET hit_count = ?, retry_action = ?, "
                    "last_review_id = ?, updated_at = ? WHERE id = ?",
                    (
                        int(existing.get("hit_count") or 0) + 1,
                        retry_action,
                        review_action_id,
                        now,
                        existing["id"],
                    ),
                )
            else:
                self.db.execute(
                    """
                    INSERT INTO failure_mode_stat
                      (id, tenant_id, failure_mode, retry_action, hit_count,
                       last_review_id, updated_at)
                    VALUES (?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        new_id("failstat"),
                        tenant_id,
                        text,
                        retry_action,
                        review_action_id,
                        now,
                    ),
                )
            recorded.append(text)
            if self.metrics is not None:
                try:
                    self.metrics.incr(
                        "review.failure_mode", failure_mode=text
                    )
                except Exception:
                    pass
        return recorded

    def _write_offline_sample(
        self,
        *,
        tenant_id: str,
        kind: str,
        item_id: str,
        task_id: str | None,
        previous_decision: Any,
        new_decision: str,
        reviewer: str,
        reason: str | None,
        detail: Mapping[str, Any],
        now: str,
    ) -> str:
        sample_id = new_id("evalsample")
        self.db.execute(
            """
            INSERT INTO offline_eval_sample
              (id, tenant_id, run_id, case_id, task_id, source_type,
               input_json, expected_json, actual_json, label, label_source,
               reviewer, created_at)
            VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, 'human_review', ?, ?)
            """,
            (
                sample_id,
                tenant_id,
                item_id,
                task_id,
                f"review:{kind}",
                json.dumps(
                    {
                        "kind": kind,
                        "item_id": item_id,
                        "detail": dict(detail or {}),
                    },
                    ensure_ascii=False,
                    default=str,
                ),
                json.dumps({"label": new_decision, "reason": reason}, ensure_ascii=False, default=str),
                json.dumps(
                    {"decision": previous_decision},
                    ensure_ascii=False,
                    default=str,
                ),
                new_decision,
                reviewer,
                now,
            ),
        )
        return sample_id

    def decide(
        self,
        *,
        tenant_id: str = "tenant_demo",
        kind: str,
        item_id: str,
        decision: str,
        reviewer: str = "human_reviewer",
        reason: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized_kind = str(kind or "").strip().casefold()
        normalized_decision = str(decision or "").strip().casefold()
        allowed = _ALLOWED.get(normalized_kind)
        if allowed is None:
            raise ValidationError(
                "unsupported review kind", details={"kind": kind}
            )
        if normalized_decision not in allowed:
            raise ValidationError(
                "invalid review decision",
                details={
                    "kind": normalized_kind,
                    "decision": decision,
                    "allowed": sorted(allowed),
                },
            )
        row = self._load_item(tenant_id, normalized_kind, item_id)
        detail_data = dict(detail or {})
        now = iso_now()
        action_id = new_id("review")
        task_id: str | None = None
        previous_decision: Any = None
        original_decision: Any = None
        failure_modes: list[str] = []
        feedback_name = self._feedback_name(normalized_kind, normalized_decision)
        memory_feedback_result: Any | None = None
        promoted_memory_id: str | None = None

        if normalized_kind == "quality_evaluation":
            original_decision = row.get("decision")
            previous_decision = row.get("reviewed_decision") or row.get("decision")
            failure_modes = [
                str(item)
                for item in _json(row.get("failure_modes_json"), [])
                if str(item).strip()
            ]
            task_id = row.get("task_id")
            self.db.execute(
                """
                UPDATE quality_evaluation
                   SET reviewed_decision = ?, review_note = ?, reviewed_by = ?,
                       reviewed_at = ?, human_review_required = 0
                 WHERE id = ? AND tenant_id = ?
                """,
                (
                    normalized_decision,
                    reason,
                    reviewer,
                    now,
                    item_id,
                    tenant_id,
                ),
            )
        elif normalized_kind == "dedup_relation":
            previous_decision = row.get("reviewed_decision") or row.get("decision")
            canonical = (
                "duplicate"
                if normalized_decision in {"duplicate", "fail"}
                else "keep"
            )
            self.db.execute(
                """
                UPDATE dedup_relation
                   SET reviewed_decision = ?, review_note = COALESCE(?, review_note),
                       human_review_required = 0, updated_at = ?
                 WHERE id = ? AND tenant_id = ?
                """,
                (canonical, reason, now, item_id, tenant_id),
            )
            if row.get("source_type") == "segment":
                segment = self.db.fetchone(
                    "SELECT task_id FROM segment WHERE id = ?",
                    (str(row.get("source_id") or ""),),
                )
                task_id = segment.get("task_id") if segment else None
            else:
                task_id = str(row.get("source_id") or "") or None
        else:  # memory_candidate
            previous_decision = row.get("status") or row.get("decision")
            task_id = row.get("source_id") if row.get("source_type") == "generation_task" else None
            if normalized_decision in {"promote", "pass"}:
                if self.memory_service is not None:
                    promoted = self.memory_service.promote_candidate(
                        item_id, tenant_id
                    )
                else:
                    self.db.execute(
                        "UPDATE memory_candidate SET status = 'promoted', updated_at = ? WHERE id = ?",
                        (now, item_id),
                    )
                    promoted = None
                promoted_memory_id = getattr(promoted, "id", None)
                if not task_id:
                    task_id = getattr(promoted, "source_id", None)
            elif normalized_decision in {"reject", "fail"}:
                self.db.execute(
                    "UPDATE memory_candidate SET status = 'rejected', updated_at = ? "
                    "WHERE id = ? AND tenant_id = ?",
                    (now, item_id, tenant_id),
                )
            else:
                self.db.execute(
                    "UPDATE memory_candidate SET status = 'pending', updated_at = ? "
                    "WHERE id = ? AND tenant_id = ?",
                    (now, item_id, tenant_id),
                )

        self.db.execute(
            """
            INSERT INTO human_review_action
              (id, tenant_id, review_kind, item_id, task_id, reviewer,
               previous_decision, new_decision, reason, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action_id,
                tenant_id,
                normalized_kind,
                item_id,
                task_id,
                reviewer,
                None if previous_decision is None else str(previous_decision),
                normalized_decision,
                reason,
                json.dumps(detail_data, ensure_ascii=False, default=str),
                now,
            ),
        )

        sample_id = self._write_offline_sample(
            tenant_id=tenant_id,
            kind=normalized_kind,
            item_id=item_id,
            task_id=task_id,
            previous_decision=previous_decision,
            new_decision=normalized_decision,
            reviewer=reviewer,
            reason=reason,
            detail=detail_data,
            now=now,
        )

        if self.memory_service is not None:
            try:
                feedback_detail = {
                    "confidence": float(detail_data.get("confidence", 0.8)),
                    "review_id": action_id,
                    "review_kind": normalized_kind,
                    "review_decision": normalized_decision,
                    "reason": reason,
                }
                memory_feedback_result = self.memory_service.feedback(
                    task_id=str(task_id or f"review:{item_id}"),
                    feedback=feedback_name,
                    memory_id=promoted_memory_id,
                    tenant_id=tenant_id,
                    detail=feedback_detail,
                )
            except Exception as exc:
                memory_feedback_result = {
                    "error": type(exc).__name__,
                    "adjusted_count": 0,
                }

        recorded_modes = self._record_failure_modes(
            tenant_id, failure_modes, action_id, now
        )

        if self.audit is not None:
            try:
                self.audit.log(
                    "quality.review.decided",
                    tenant_id=tenant_id,
                    user_id=reviewer,
                    trace_id=action_id,
                    resource_type="human_review_action",
                    resource_id=action_id,
                    status="ok",
                    detail={
                        "review_id": action_id,
                        "kind": normalized_kind,
                        "item_id": item_id,
                        "task_id": task_id,
                        "reviewer": reviewer,
                        "previous_decision": previous_decision,
                        "new_decision": normalized_decision,
                        "reason": reason,
                        "memory_feedback": (
                            (memory_feedback_result or {}).get("feedback")
                            if isinstance(memory_feedback_result, dict)
                            else None
                        ),
                        "failure_modes_recorded": len(recorded_modes),
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr(
                    "review.decision", kind=normalized_kind, decision=normalized_decision
                )
                if recorded_modes:
                    self.metrics.incr("review.feedback")
            except Exception:
                pass

        return {
            "review_id": action_id,
            "id": action_id,
            "tenant_id": tenant_id,
            "kind": normalized_kind,
            "item_id": item_id,
            "task_id": task_id,
            "reviewer": reviewer,
            "previous_decision": previous_decision,
            "original_decision": original_decision,
            "new_decision": normalized_decision,
            "decision": normalized_decision,
            "reason": reason,
            "decided_at": now,
            "created_at": now,
            "sample_id": sample_id,
            "memory_feedback": memory_feedback_result,
            "failure_modes_recorded": recorded_modes,
            "failure_modes": recorded_modes,
            "promoted_memory_id": promoted_memory_id,
            "detail": detail_data,
        }

    def list_actions(
        self, tenant_id: str = "tenant_demo", *, limit: int = 100
    ) -> dict[str, Any]:
        rows = self.db.fetchall(
            "SELECT * FROM human_review_action WHERE tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (tenant_id, max(1, min(int(limit or 100), 500))),
        )
        items = []
        for row in rows:
            item = dict(row)
            item["detail"] = _json(item.pop("detail_json", None), {})
            items.append(item)
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def metrics_summary(self) -> dict[str, Any]:
        actions = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM human_review_action"
        ) or {}
        modes = self.db.fetchone(
            "SELECT COALESCE(SUM(hit_count), 0) AS total FROM failure_mode_stat"
        ) or {}
        samples = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM offline_eval_sample WHERE source_type LIKE 'review:%'"
        ) or {}
        return {
            "actions": int(actions.get("total") or 0),
            "failure_mode_hits": int(modes.get("total") or 0),
            "review_samples": int(samples.get("total") or 0),
        }


__all__ = ["ReviewDecisionService"]
