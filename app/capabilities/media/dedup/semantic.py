"""V3-3 cross-video / cross-segment vector semantic dedup layer."""

from __future__ import annotations

import json
from typing import Any

from app.domain.models.dedup import DedupDecision
from app.domain.ids import new_id


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _add_relation(
    db: Any,
    store: Any | None,
    *,
    tenant_id: str,
    source_id: str,
    candidate_id: str,
    similarity: float,
    decision: str,
    time_offset_ms: int | None,
    source_segment_range: str,
    target_segment_range: str,
) -> str:
    if store is not None and hasattr(store, "add_dedup_relation"):
        relation = store.add_dedup_relation(
            tenant_id=tenant_id,
            source_type="segment",
            source_id=source_id,
            candidate_type="segment",
            candidate_id=candidate_id,
            level="semantic",
            dedup_level="semantic_segment",
            similarity=similarity,
            time_offset_ms=time_offset_ms,
            source_segment_range=source_segment_range,
            target_segment_range=target_segment_range,
            decision=decision,
            human_review_required=(decision == "suspected_duplicate"),
        )
        return str(relation["id"])
    relation_id = new_id("dedup")
    db.execute(
        """
        INSERT INTO dedup_relation
          (id, tenant_id, source_type, source_id, candidate_type, candidate_id,
           level, dedup_level, similarity, time_offset_ms, source_segment_range,
           target_segment_range, decision, human_review_required, reviewed_decision,
           review_note, created_at, updated_at)
        VALUES (?, ?, 'segment', ?, 'segment', ?, 'semantic', 'semantic_segment',
                ?, ?, ?, ?, ?, ?, NULL, NULL, datetime('now'), datetime('now'))
        """,
        (
            relation_id,
            tenant_id,
            source_id,
            candidate_id,
            float(similarity),
            time_offset_ms,
            source_segment_range,
            target_segment_range,
            decision,
            1 if decision == "suspected_duplicate" else 0,
        ),
    )
    return relation_id


def check_semantic_segment(
    db: Any,
    vector_store: Any,
    store: Any | None = None,
    *,
    text: str,
    tenant_id: str,
    segment_id: str,
    video_id: str | None = None,
    project_id: str | None = None,
    canvas_id: str | None = None,
    memory_type: str = "artifact_memory",
    start_ms: int | None = None,
    threshold_duplicate: float = 0.92,
    threshold_suspect: float = 0.78,
    top_k: int = 20,
) -> DedupDecision:
    content = (text or "").strip()
    if not content:
        return DedupDecision(
            decision="unique",
            level="semantic_segment",
            similarity=0.0,
            reasons=["empty_content"],
        )
    filters = {
        "tenant_id": tenant_id,
        "project_id": project_id,
        "canvas_id": canvas_id,
        "memory_type": memory_type,
    }
    try:
        hits = vector_store.search(content, top_k=max(1, int(top_k)), filters=filters)
    except Exception:
        hits = []

    best: tuple[float, str, dict[str, Any], dict[str, Any]] | None = None
    for hit in hits:
        metadata = dict(getattr(hit, "metadata", None) or {})
        candidate_segment_id = metadata.get("segment_id")
        if not candidate_segment_id or str(candidate_segment_id) == segment_id:
            continue
        if str(metadata.get("tenant_id") or "") != str(tenant_id):
            continue
        if (metadata.get("project_id") or None) != (project_id or None):
            continue
        if (metadata.get("canvas_id") or None) != (canvas_id or None):
            continue
        if str(metadata.get("memory_type") or memory_type) != memory_type:
            continue
        row = db.fetchone(
            "SELECT * FROM segment WHERE id = ?", (str(candidate_segment_id),)
        )
        if not row or str(row.get("tenant_id") or "") != str(tenant_id):
            continue
        score = _clamp(float(getattr(hit, "score", 0.0) or 0.0))
        if best is None or score > best[0]:
            best = (score, str(candidate_segment_id), metadata, dict(row))

    if best is None:
        return DedupDecision(
            decision="unique",
            level="semantic_segment",
            similarity=0.0,
            reasons=["no_semantic_segment_candidate"],
        )
    similarity, candidate_id, metadata, candidate_row = best
    decision_value = "unique"
    if similarity >= float(threshold_duplicate):
        decision_value = "duplicate"
    elif similarity >= float(threshold_suspect):
        decision_value = "suspected_duplicate"
    if similarity < float(threshold_suspect):
        return DedupDecision(
            decision="unique",
            level="semantic_segment",
            similarity=round(similarity, 4),
            candidate_type="segment",
            candidate_id=candidate_id,
            reasons=[f"below_threshold:vector_similarity={similarity:.4f}"],
        )
    candidate_start = candidate_row.get("start_ms")
    offset = None
    if start_ms is not None and candidate_start is not None:
        try:
            offset = int(start_ms) - int(candidate_start)
        except (TypeError, ValueError):
            offset = None
    candidate_meta = candidate_row.get("metadata_json")
    if isinstance(candidate_meta, str):
        try:
            candidate_meta = json.loads(candidate_meta)
        except (TypeError, ValueError):
            candidate_meta = {}
    if not isinstance(candidate_meta, dict):
        candidate_meta = {}
    relation_id = _add_relation(
        db,
        store,
        tenant_id=tenant_id,
        source_id=segment_id,
        candidate_id=candidate_id,
        similarity=round(similarity, 4),
        decision=decision_value,
        time_offset_ms=offset,
        source_segment_range=json.dumps(
            {"segment_id": segment_id, "video_id": video_id, "start_ms": start_ms},
            ensure_ascii=False,
        ),
        target_segment_range=json.dumps(
            {
                "segment_id": candidate_id,
                "video_id": candidate_row.get("video_id") or metadata.get("video_id"),
                "start_ms": candidate_start,
            },
            ensure_ascii=False,
        ),
    )
    return DedupDecision(
        decision=decision_value,
        level="semantic_segment",
        similarity=round(similarity, 4),
        candidate_type="segment",
        candidate_id=candidate_id,
        relation_id=relation_id,
        human_review_required=(decision_value == "suspected_duplicate"),
        reasons=[
            f"vector_similarity:{similarity:.4f}",
            f"candidate_segment:{candidate_id}",
        ],
    )


__all__ = ["check_semantic_segment"]
