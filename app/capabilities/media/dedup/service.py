from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from datetime import datetime, timezone
from typing import Any

from app.domain.ids import sha256_text
from app.domain.models.dedup import DedupDecision, VideoFingerprint
from app.domain.ports import (
    DatabasePort,
    MemoryStorePort,
    TextDeduper,
    VectorStore,
    VideoFingerprinter,
)
from app.domain.models.memory import MemoryItem
from app.domain.text import tokenize


_VECTOR_DUPLICATE_THRESHOLD = 0.90
_VECTOR_SUSPECT_THRESHOLD = 0.75


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _is_expired(ttl_at: str | None) -> bool:
    if not ttl_at:
        return False
    try:
        value = ttl_at.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= datetime.now(timezone.utc)
    except ValueError:
        return False


class Deduplicator:
    """Layered duplicate detection: exact hash, text similarity, semantics."""

    def __init__(
        self,
        db: DatabasePort,
        vector_store: VectorStore,
        text_deduper: TextDeduper,
        video_fingerprinter: VideoFingerprinter,
        store: MemoryStorePort,
    ) -> None:
        self.db = db
        self.vector_store = vector_store
        self.store = store
        self.text_deduper = text_deduper
        self.video_fingerprinter = video_fingerprinter

    @staticmethod
    def _keyword_similarity(left: str, right: str) -> float:
        left_tokens = set(tokenize(left))
        right_tokens = set(tokenize(right))
        if not left_tokens or not right_tokens:
            return 0.0
        overlap = len(left_tokens & right_tokens)
        if not overlap:
            return 0.0
        if left_tokens == right_tokens:
            return 1.0
        jaccard = overlap / len(left_tokens | right_tokens)
        containment = overlap / min(len(left_tokens), len(right_tokens))
        return _clamp(max(jaccard, containment * 0.90))

    def _text_similarity(self, left: str, right: str) -> tuple[float, str]:
        result = self.text_deduper.compare(left, right)
        return _clamp(result.similarity), result.method

    @staticmethod
    def _matches_scope(
        item: MemoryItem,
        project_id: str | None,
        canvas_id: str | None,
        memory_type: str | None,
    ) -> bool:
        if project_id is not None and item.project_id != project_id:
            return False
        if canvas_id is not None and item.canvas_id != canvas_id:
            return False
        if memory_type is not None and item.memory_type != memory_type:
            return False
        return True

    def _resolve_vector_candidate(
        self,
        hit_item_id: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        canvas_id: str | None,
        memory_type: str | None,
    ) -> MemoryItem | None:
        item = self.store.get(hit_item_id)
        if item is None:
            return None
        if item.tenant_id != tenant_id or item.user_id != user_id:
            return None
        if item.status != "active":
            return None
        if _is_expired(item.ttl_at):
            return None
        if not self._matches_scope(item, project_id, canvas_id, memory_type):
            return None
        return item

    def check_memory(
        self,
        content: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_type: str | None = None,
        threshold_duplicate: float = 0.92,
        threshold_suspect: float = 0.72,
        *,
        source_type: str = "memory",
        source_id: str | None = None,
    ) -> DedupDecision:
        content_text = (content or "").strip()
        if not content_text:
            return DedupDecision(
                decision="unique",
                level="text",
                similarity=0.0,
                reasons=["empty_content"],
            )

        content_hash = sha256_text(content_text)

        # 1) Exact content hash within the same tenant/user and active set.
        exact_candidates = [
            item
            for item in self.store.find_by_hash(
                tenant_id,
                content_hash,
                user_id=user_id,
                status="active",
                limit=20,
            )
            if self._matches_scope(item, project_id, canvas_id, memory_type)
            and not _is_expired(item.ttl_at)
        ]
        if exact_candidates:
            candidate = exact_candidates[0]
            relation = self.store.add_dedup_relation(
                tenant_id=tenant_id,
                source_type=source_type,
                source_id=source_id or f"memory_candidate:{content_hash}",
                candidate_type="memory",
                candidate_id=candidate.id,
                level="text",
                similarity=1.0,
                decision="duplicate",
            )
            return DedupDecision(
                decision="duplicate",
                level="text",
                similarity=1.0,
                candidate_type="memory",
                candidate_id=candidate.id,
                duplicate_of_memory_id=candidate.id,
                relation_id=relation["id"],
                reasons=["content_hash_match"],
            )

        best_text_similarity = 0.0
        best_text_candidate: MemoryItem | None = None
        best_text_method = ""
        best_vector_similarity = 0.0
        best_vector_candidate: MemoryItem | None = None

        # 2) SequenceMatcher / keyword similarity over active candidates.
        candidates = self.store.list_candidates(
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            memory_types=[memory_type] if memory_type else None,
            status="active",
            limit=500,
        )
        for candidate in candidates:
            if _is_expired(candidate.ttl_at):
                continue
            similarity, method = self._text_similarity(content_text, candidate.content)
            if similarity > best_text_similarity:
                best_text_similarity = similarity
                best_text_candidate = candidate
                best_text_method = method

        # 3) Semantic similarity from the vector index.
        filters: dict[str, Any] = {
            "tenant_id": tenant_id,
            "user_id": user_id,
        }
        if project_id is not None:
            filters["project_id"] = project_id
        if canvas_id is not None:
            filters["canvas_id"] = canvas_id
        if memory_type is not None:
            filters["memory_type"] = memory_type

        try:
            vector_hits = self.vector_store.search(content_text, top_k=20, filters=filters)
        except Exception:
            vector_hits = []

        for hit in vector_hits:
            semantic_score = _clamp(float(hit.score))
            if semantic_score <= 0:
                continue
            candidate = self._resolve_vector_candidate(
                hit.item_id,
                tenant_id,
                user_id,
                project_id,
                canvas_id,
                memory_type,
            )
            if candidate is None:
                continue
            if semantic_score > best_vector_similarity:
                best_vector_similarity = semantic_score
                best_vector_candidate = candidate

        duplicate_options: list[tuple[float, MemoryItem, str, str]] = []
        if (
            best_text_candidate is not None
            and best_text_similarity >= float(threshold_duplicate)
        ):
            duplicate_options.append(
                (
                    best_text_similarity,
                    best_text_candidate,
                    "text",
                    best_text_method,
                )
            )
        if (
            best_vector_candidate is not None
            and best_vector_similarity >= _VECTOR_DUPLICATE_THRESHOLD
        ):
            duplicate_options.append(
                (
                    best_vector_similarity,
                    best_vector_candidate,
                    "semantic",
                    "vector_similarity",
                )
            )

        suspect_options: list[tuple[float, MemoryItem, str, str]] = []
        if (
            best_text_candidate is not None
            and best_text_similarity >= float(threshold_suspect)
        ):
            suspect_options.append(
                (
                    best_text_similarity,
                    best_text_candidate,
                    "text",
                    best_text_method,
                )
            )
        if (
            best_vector_candidate is not None
            and best_vector_similarity >= _VECTOR_SUSPECT_THRESHOLD
        ):
            suspect_options.append(
                (
                    best_vector_similarity,
                    best_vector_candidate,
                    "semantic",
                    "vector_similarity",
                )
            )

        selected_option: tuple[float, MemoryItem, str, str] | None = None
        decision_value = "unique"
        if duplicate_options:
            selected_option = max(duplicate_options, key=lambda option: option[0])
            decision_value = "duplicate"
        elif suspect_options:
            selected_option = max(suspect_options, key=lambda option: option[0])
            decision_value = "suspected_duplicate"

        if selected_option is None:
            best_similarity = max(best_text_similarity, best_vector_similarity)
            visible_candidate = (
                best_text_candidate
                if best_text_similarity >= best_vector_similarity
                else best_vector_candidate
            )
            if visible_candidate is None:
                return DedupDecision(
                    decision="unique",
                    level="text",
                    similarity=0.0,
                    reasons=["no_candidate"],
                )
            method = (
                best_text_method
                if best_text_similarity >= best_vector_similarity
                else "vector_similarity"
            )
            return DedupDecision(
                decision="unique",
                level="text" if best_text_similarity >= best_vector_similarity else "semantic",
                similarity=round(best_similarity, 4),
                candidate_type="memory",
                candidate_id=visible_candidate.id,
                reasons=[f"below_threshold:{method}={best_similarity:.4f}"],
            )

        best_similarity, best_candidate, best_level, best_method = selected_option

        relation = self.store.add_dedup_relation(
            tenant_id=tenant_id,
            source_type=source_type,
            source_id=source_id or f"memory_candidate:{content_hash}",
            candidate_type="memory",
            candidate_id=best_candidate.id,
            level=best_level,
            similarity=round(best_similarity, 4),
            decision=decision_value,
        )
        return DedupDecision(
            decision=decision_value,
            level=best_level,
            similarity=round(best_similarity, 4),
            candidate_type="memory",
            candidate_id=best_candidate.id,
            duplicate_of_memory_id=best_candidate.id,
            relation_id=relation["id"],
            reasons=[f"{best_method}:{best_similarity:.4f}"],
        )

    def check_file(
        self,
        tenant_id: str,
        sha256: str,
        candidate_type: str = "artifact",
        candidate_id: str | None = None,
        *,
        source_id: str | None = None,
    ) -> DedupDecision:
        normalized_hash = (sha256 or "").strip().lower()
        if not normalized_hash:
            return DedupDecision(
                decision="unique",
                level="file",
                similarity=0.0,
                reasons=["missing_sha256"],
            )

        artifact: dict[str, Any] | None = None
        if candidate_id is not None:
            artifact = self.db.fetchone(
                "SELECT * FROM artifact WHERE tenant_id = ? AND id = ?",
                (tenant_id, candidate_id),
            )
            if artifact is not None and (
                (artifact.get("sha256") or "").strip().lower() != normalized_hash
            ):
                artifact = None

        if artifact is None:
            artifact = self.db.fetchone(
                """
                SELECT * FROM artifact
                 WHERE tenant_id = ? AND lower(sha256) = ?
                 ORDER BY created_at DESC
                 LIMIT 1
                """,
                (tenant_id, normalized_hash),
            )

        if artifact is None:
            return DedupDecision(
                decision="unique",
                level="file",
                similarity=0.0,
                candidate_type=candidate_type,
                reasons=["no_artifact_hash_match"],
            )

        relation = self.store.add_dedup_relation(
            tenant_id=tenant_id,
            source_type="memory" if source_id else "file",
            source_id=source_id or normalized_hash,
            candidate_type=candidate_type,
            candidate_id=artifact["id"],
            level="file",
            similarity=1.0,
            decision="duplicate",
        )
        return DedupDecision(
            decision="duplicate",
            level="file",
            similarity=1.0,
            candidate_type=candidate_type,
            candidate_id=artifact["id"],
            duplicate_of_memory_id=None,
            relation_id=relation["id"],
            reasons=["artifact_sha256_match"],
        )

    def check_video_segment(
        self,
        video_fingerprint: VideoFingerprint | dict[str, Any] | str,
        tenant_id: str,
        *,
        exclude_video_id: str | None = None,
        source_id: str | None = None,
    ) -> DedupDecision:
        """Layer 2: proven-audit-style segment fingerprint/time-offset match."""

        if isinstance(video_fingerprint, str):
            query = VideoFingerprint(phash=video_fingerprint)
        elif isinstance(video_fingerprint, dict):
            try:
                query = VideoFingerprint(**video_fingerprint)
            except Exception:
                query = VideoFingerprint(phash=str(video_fingerprint.get("phash", "")))
        else:
            query = video_fingerprint

        rows = self.db.fetchall(
            "SELECT id, fingerprint_json FROM video_source WHERE tenant_id = ?",
            (tenant_id,),
        )
        best: tuple[float, dict[str, Any], dict[str, Any]] | None = None
        for row in rows:
            if exclude_video_id and row["id"] == exclude_video_id:
                continue
            try:
                candidate = VideoFingerprint(
                    **json.loads(row.get("fingerprint_json") or "{}")
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            matches = self.video_fingerprinter.detect_segment_matches(query, candidate)
            for match in matches:
                if best is None or match.similarity > best[0]:
                    best = (match.similarity, row, match.model_dump())

        if best is None:
            return DedupDecision(
                decision="unique",
                level="video_segment",
                similarity=0.0,
                reasons=["no_provena_segment_match"],
            )

        similarity, row, match = best
        decision_value = "duplicate" if similarity >= 0.92 else "suspected_duplicate"
        relation = self.store.add_dedup_relation(
            tenant_id=tenant_id,
            source_type="memory" if source_id else "video_segment",
            source_id=source_id or f"video_candidate:{query.phash}",
            candidate_type="video",
            candidate_id=row["id"],
            level="video_segment",
            dedup_level="video_segment",
            similarity=similarity,
            time_offset_ms=match.get("offset_ms"),
            source_segment_range=json.dumps(
                {"segment_id": match.get("query_segment_id")}, ensure_ascii=False
            ),
            target_segment_range=json.dumps(
                {"segment_id": match.get("candidate_segment_id")}, ensure_ascii=False
            ),
            decision=decision_value,
        )
        return DedupDecision(
            decision=decision_value,
            level="video_segment",
            similarity=round(similarity, 4),
            candidate_type="video",
            candidate_id=row["id"],
            duplicate_of_memory_id=None,
            relation_id=relation["id"],
            reasons=[
                f"provena_segment_match:{match.get('query_segment_id')}->{match.get('candidate_segment_id')}",
                f"offset_ms:{match.get('offset_ms')}",
            ],
        )

    def check_semantic_segment(
        self,
        text: str,
        tenant_id: str,
        segment_id: str,
        *,
        video_id: str | None = None,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_type: str = "artifact_memory",
        start_ms: int | None = None,
        threshold_duplicate: float = 0.92,
        threshold_suspect: float = 0.78,
        top_k: int = 20,
    ) -> DedupDecision:
        """V3-3 semantic segment layer: cross-video/cross-segment TopK search."""

        from app.capabilities.media.dedup.semantic import check_semantic_segment

        return check_semantic_segment(
            self.db,
            self.vector_store,
            self.store,
            text=text,
            tenant_id=tenant_id,
            segment_id=segment_id,
            video_id=video_id,
            project_id=project_id,
            canvas_id=canvas_id,
            memory_type=memory_type,
            start_ms=start_ms,
            threshold_duplicate=threshold_duplicate,
            threshold_suspect=threshold_suspect,
            top_k=top_k,
        )

    def review(
        self,
        relation_id: str,
        decision: str,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        return self.store.review_dedup(relation_id, decision, note)
