from __future__ import annotations

import json
from typing import Any


class ReviewQueueService:
    """Read-only aggregation of items marked for human review (V2-4)."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def list(
        self,
        tenant_id: str = "tenant_demo",
        *,
        limit: int = 100,
        kind: str | None = None,
    ) -> dict[str, Any]:
        max_items = max(1, min(int(limit or 100), 500))
        items: list[dict[str, Any]] = []
        selected = (kind or "").strip().casefold()
        include_all = selected in {"", "all"}

        if include_all or selected == "quality_evaluation":
            rows = self.db.fetchall(
                """
                SELECT id, task_id, target_type, target_id, quality_score,
                       overall_score, decision, failure_modes_json, created_at
                  FROM quality_evaluation
                 WHERE tenant_id = ? AND human_review_required = 1
                 ORDER BY created_at DESC
                 LIMIT ?
                """,
                (tenant_id, max_items),
            )
            for row in rows:
                try:
                    failure_modes = json.loads(row.pop("failure_modes_json", "[]") or "[]")
                except (TypeError, ValueError):
                    failure_modes = []
                items.append(
                    {
                        "kind": "quality_evaluation",
                        "review_type": "quality_gate",
                        "id": row["id"],
                        "task_id": row.get("task_id"),
                        "target_type": row.get("target_type"),
                        "target_id": row.get("target_id"),
                        "decision": row.get("decision"),
                        "quality_score": row.get("quality_score"),
                        "failure_modes": failure_modes,
                        "created_at": row.get("created_at"),
                        "human_review_required": True,
                    }
                )

        if include_all or selected == "dedup_relation":
            rows = self.db.fetchall(
                """
                SELECT id, tenant_id, source_type, source_id, candidate_type,
                       candidate_id, level, similarity, decision,
                       reviewed_decision, created_at
                  FROM dedup_relation
                 WHERE tenant_id = ?
                   AND reviewed_decision IS NULL
                   AND (decision = 'suspected_duplicate'
                        OR human_review_required = 1)
                 ORDER BY created_at DESC
                 LIMIT ?
                """,
                (tenant_id, max_items),
            )
            for row in rows:
                decision = row.get("decision")
                items.append(
                    {
                        "kind": "dedup_relation",
                        "review_type": "suspected_duplicate",
                        "id": row["id"],
                        "relation_id": row["id"],
                        "source_type": row.get("source_type"),
                        "source_id": row.get("source_id"),
                        "candidate_type": row.get("candidate_type"),
                        "candidate_id": row.get("candidate_id"),
                        "level": row.get("level"),
                        "similarity": row.get("similarity"),
                        "decision": decision,
                        "created_at": row.get("created_at"),
                        "human_review_required": True,
                    }
                )

        if include_all or selected == "memory_candidate":
            rows = self.db.fetchall(
                """
                SELECT id, memory_type, scope, decision, confidence,
                       pollution_risk, reason, source_type, source_id,
                       batch_id, status, created_at
                  FROM memory_candidate
                 WHERE tenant_id = ? AND status = 'pending'
                 ORDER BY created_at DESC
                 LIMIT ?
                """,
                (tenant_id, max_items),
            )
            for row in rows:
                items.append(
                    {
                        "kind": "memory_candidate",
                        "review_type": "quarantine",
                        "id": row["id"],
                        "memory_type": row.get("memory_type"),
                        "scope": row.get("scope"),
                        "decision": row.get("decision"),
                        "confidence": row.get("confidence"),
                        "pollution_risk": row.get("pollution_risk"),
                        "reason": row.get("reason"),
                        "source_type": row.get("source_type"),
                        "source_id": row.get("source_id"),
                        "batch_id": row.get("batch_id"),
                        "status": row.get("status"),
                        "created_at": row.get("created_at"),
                        "human_review_required": True,
                    }
                )

        items.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
        items = items[:max_items]
        by_kind: dict[str, int] = {}
        for item in items:
            by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        return {
            "tenant_id": tenant_id,
            "count": len(items),
            "items": items,
            "by_kind": by_kind,
        }


__all__ = ["ReviewQueueService"]
