from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Sequence

from app.domain.ids import iso_now, new_id, sha256_text
from app.domain.models.memory import MemoryItem, MemoryRef
from app.infrastructure.persistence.database import Database


WORKING_MEMORY = "working_memory"
SESSION_MEMORY = "session_memory"
USER_PROFILE = "user_profile"
PROJECT_MEMORY = "project_memory"
KNOWLEDGE_MEMORY = "knowledge_memory"
ARTIFACT_MEMORY = "artifact_memory"
NEGATIVE_MEMORY = "negative_memory"

MEMORY_TYPES: tuple[str, ...] = (
    WORKING_MEMORY,
    SESSION_MEMORY,
    USER_PROFILE,
    PROJECT_MEMORY,
    KNOWLEDGE_MEMORY,
    ARTIFACT_MEMORY,
    NEGATIVE_MEMORY,
)
MEMORY_STATUSES: tuple[str, ...] = (
    "active",
    "duplicate",
    "suspected_duplicate",
    "superseded",
    "forgotten",
)

_ENGLISH_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "with",
    "我",
    "你",
    "他",
    "她",
    "它",
    "的",
    "了",
    "是",
    "在",
    "和",
    "与",
    "有",
    "就",
    "不",
    "也",
    "很",
    "这",
    "那",
    "吗",
    "呢",
    "啊",
    "吧",
}


def tokenize(text: str) -> list[str]:
    """Tokenize mixed Chinese/English text for keyword scoring and dedup."""

    normalized = (text or "").strip().lower()
    if not normalized:
        return []
    tokens = _ENGLISH_TOKEN_RE.findall(normalized)
    tokens.extend(_CJK_CHAR_RE.findall(normalized))
    for block in _CJK_BLOCK_RE.findall(normalized):
        tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
    return tokens


def extract_keywords(text: str, limit: int = 20) -> list[str]:
    tokens = [
        token
        for token in tokenize(text)
        if token not in _STOPWORDS and len(token) > 1
    ]
    if not tokens:
        return []
    counts = Counter(tokens)
    return [token for token, _ in counts.most_common(max(1, limit))]


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _clamp(value: float, lower: float = 0.0, upper: float = 1.0) -> float:
    return max(lower, min(upper, value))


def _row_to_memory(row: dict[str, Any]) -> MemoryItem:
    data = dict(row)
    data["metadata"] = _json_value(data.pop("metadata_json", None), {})
    data["keywords"] = _json_value(data.pop("keywords_json", None), [])
    data["embedding"] = _json_value(data.pop("embedding_json", None), [])
    return MemoryItem(**data)


class MemoryStore:
    """SQLite-backed memory metadata store."""

    _UPDATABLE_FIELDS = {
        "project_id",
        "canvas_id",
        "memory_type",
        "scope",
        "title",
        "content",
        "content_hash",
        "keywords",
        "embedding",
        "importance",
        "confidence",
        "quality_score",
        "ttl_at",
        "status",
        "version",
        "parent_memory_id",
        "source_type",
        "source_id",
        "duplicate_of_memory_id",
        "similarity",
        "metadata",
        "batch_id",
        "valid_time",
        "transaction_time",
        "superseded_by",
        "last_accessed_at",
        "access_count",
        "updated_at",
    }

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Memory CRUD
    # ------------------------------------------------------------------
    def create(
        self,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_type: str = PROJECT_MEMORY,
        scope: str = "project",
        title: str = "",
        content: str = "",
        importance: float = 0.5,
        confidence: float | None = None,
        quality_score: float = 0.5,
        ttl_at: str | None = None,
        status: str = "active",
        version: int = 1,
        parent_memory_id: str | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        duplicate_of_memory_id: str | None = None,
        similarity: float | None = None,
        metadata: dict[str, Any] | None = None,
        embedding: list[float] | None = None,
        batch_id: str | None = None,
        valid_time: str | None = None,
        transaction_time: str | None = None,
        superseded_by: str | None = None,
        *,
        id: str | None = None,
        keywords: list[str] | None = None,
    ) -> MemoryItem:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        if not user_id:
            raise ValueError("user_id is required")
        memory_type = memory_type or PROJECT_MEMORY
        if not content or not content.strip():
            raise ValueError("content is required")

        memory_id = id or new_id("mem")
        now = iso_now()
        scope = scope or "project"
        status = status or "active"
        cleaned_content = content.strip()
        content_hash = sha256_text(cleaned_content)
        keyword_list = (
            list(keywords) if keywords is not None else extract_keywords(cleaned_content)
        )
        embedding_list = list(embedding or [])
        metadata_dict = dict(metadata or {})

        self.db.execute(
            """
            INSERT INTO memory_item
              (id, tenant_id, user_id, project_id, canvas_id, memory_type,
               scope, title, content, content_hash, keywords_json,
               embedding_json, importance, confidence, quality_score, ttl_at, status,
               version, parent_memory_id, source_type, source_id,
               duplicate_of_memory_id, similarity, metadata_json, batch_id,
               valid_time, transaction_time, superseded_by,
               created_at, updated_at, last_accessed_at, access_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id,
                tenant_id,
                user_id,
                project_id,
                canvas_id,
                memory_type,
                scope,
                title or "",
                cleaned_content,
                content_hash,
                json.dumps(keyword_list, ensure_ascii=False),
                json.dumps(embedding_list),
                _clamp(float(importance)),
                _clamp(float(confidence)) if confidence is not None else None,
                _clamp(float(quality_score)),
                ttl_at,
                status,
                int(version),
                parent_memory_id,
                source_type,
                source_id,
                duplicate_of_memory_id,
                float(similarity) if similarity is not None else None,
                json.dumps(metadata_dict, ensure_ascii=False, default=str),
                batch_id,
                valid_time or now,
                transaction_time or now,
                superseded_by,
                now,
                now,
                None,
                0,
            ),
        )
        created = self.get(memory_id)
        if created is None:
            raise RuntimeError("failed to create memory_item")
        return created

    def get(self, memory_id: str) -> MemoryItem | None:
        row = self.db.fetchone("SELECT * FROM memory_item WHERE id = ?", (memory_id,))
        return _row_to_memory(row) if row else None

    def update(self, memory_id: str, **fields: Any) -> MemoryItem:
        existing = self.get(memory_id)
        if existing is None:
            raise KeyError(f"memory not found: {memory_id}")
        if not fields:
            return existing

        values: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in self._UPDATABLE_FIELDS:
                raise ValueError(f"field is not updatable: {key}")
            if key == "metadata":
                values["metadata_json"] = json.dumps(
                    dict(value or {}), ensure_ascii=False, default=str
                )
            elif key == "keywords":
                values["keywords_json"] = json.dumps(list(value or []), ensure_ascii=False)
            elif key == "embedding":
                values["embedding_json"] = json.dumps(list(value or []))
            elif key in {"importance", "quality_score"}:
                values[key] = _clamp(float(value))
            elif key == "confidence":
                values[key] = _clamp(float(value)) if value is not None else None
            else:
                values[key] = value

        if "content" in fields and "content_hash" not in fields:
            values["content_hash"] = sha256_text(str(fields["content"]).strip())
        values["updated_at"] = fields.get("updated_at") or iso_now()

        assignments = ", ".join(f"{column} = ?" for column in values)
        params = list(values.values()) + [memory_id]
        self.db.execute(
            f"UPDATE memory_item SET {assignments} WHERE id = ?",
            params,
        )
        updated = self.get(memory_id)
        if updated is None:
            raise RuntimeError("memory disappeared during update")
        return updated

    def touch_access(self, memory_id: str) -> MemoryItem | None:
        self.db.execute(
            """
            UPDATE memory_item
               SET access_count = access_count + 1,
                   last_accessed_at = ?
             WHERE id = ?
            """,
            (iso_now(), memory_id),
        )
        return self.get(memory_id)

    def find_by_hash(
        self,
        tenant_id: str,
        content_hash: str,
        *,
        user_id: str | None = None,
        status: str | Sequence[str] | None = "active",
        limit: int = 5,
    ) -> list[MemoryItem]:
        conditions = ["tenant_id = ?", "content_hash = ?"]
        params: list[Any] = [tenant_id, content_hash]
        if user_id is not None:
            conditions.append("user_id = ?")
            params.append(user_id)
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            placeholders = ", ".join("?" for _ in statuses)
            conditions.append(f"status IN ({placeholders})")
            params.extend(statuses)
        params.append(max(1, int(limit)))
        rows = self.db.fetchall(
            f"""
            SELECT * FROM memory_item
             WHERE {' AND '.join(conditions)}
             ORDER BY updated_at DESC
             LIMIT ?
            """,
            params,
        )
        return [_row_to_memory(row) for row in rows]

    def list_candidates(
        self,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_types: Sequence[str] | str | None = None,
        status: str | Sequence[str] | None = "active",
        limit: int = 500,
    ) -> list[MemoryItem]:
        conditions = ["tenant_id = ?", "user_id = ?"]
        params: list[Any] = [tenant_id, user_id]
        if project_id is not None:
            conditions.append("project_id = ?")
            params.append(project_id)
        if canvas_id is not None:
            conditions.append("canvas_id = ?")
            params.append(canvas_id)
        if memory_types is not None:
            types = [memory_types] if isinstance(memory_types, str) else list(memory_types)
            if types:
                placeholders = ", ".join("?" for _ in types)
                conditions.append(f"memory_type IN ({placeholders})")
                params.extend(types)
        if status is not None:
            statuses = [status] if isinstance(status, str) else list(status)
            if statuses:
                placeholders = ", ".join("?" for _ in statuses)
                conditions.append(f"status IN ({placeholders})")
                params.extend(statuses)
        params.append(max(1, min(int(limit), 5000)))
        rows = self.db.fetchall(
            f"""
            SELECT * FROM memory_item
             WHERE {' AND '.join(conditions)}
             ORDER BY importance DESC, updated_at DESC
             LIMIT ?
            """,
            params,
        )
        return [_row_to_memory(row) for row in rows]

    def search_keyword(
        self,
        query: str,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_types: Sequence[str] | str | None = None,
        limit: int = 50,
    ) -> list[tuple[MemoryItem, float]]:
        query_text = (query or "").strip()
        if not query_text:
            return []
        query_tokens = [token for token in tokenize(query_text) if token not in _STOPWORDS]
        if not query_tokens:
            query_tokens = tokenize(query_text)
        query_terms = set(query_tokens)
        if not query_terms:
            return []

        candidates = self.list_candidates(
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            memory_types=memory_types,
            status="active",
            limit=max(200, min(int(limit) * 10, 2000)),
        )
        scored: list[tuple[MemoryItem, float]] = []
        normalized_query = query_text.lower()
        for item in candidates:
            haystack = f"{item.title}\n{item.content}"
            document_tokens = set(tokenize(haystack))
            if not document_tokens:
                continue
            overlap = query_terms & document_tokens
            if not overlap:
                continue
            coverage = len(overlap) / len(query_terms)
            jaccard = len(overlap) / len(query_terms | document_tokens)
            score = 0.72 * coverage + 0.28 * jaccard
            if len(normalized_query) >= 2 and normalized_query in haystack.lower():
                score = max(score, 0.92)
            if item.title and normalized_query in item.title.lower():
                score = max(score, 0.95)
            if normalized_query == item.content.strip().lower():
                score = 1.0
            scored.append((item, _clamp(round(score, 4))))

        scored.sort(key=lambda pair: (pair[1], pair[0].importance), reverse=True)
        return scored[: max(1, int(limit))]

    # ------------------------------------------------------------------
    # Lineage
    # ------------------------------------------------------------------
    def add_lineage(
        self,
        tenant_id: str,
        child_type: str,
        child_id: str,
        parent_type: str,
        parent_id: str,
        relation: str,
        depth: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        lineage_id = new_id("lineage")
        created_at = iso_now()
        self.db.execute(
            """
            INSERT INTO lineage
              (id, tenant_id, child_type, child_id, parent_type, parent_id,
               relation, depth, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lineage_id,
                tenant_id,
                child_type,
                child_id,
                parent_type,
                parent_id,
                relation,
                max(1, int(depth)),
                json.dumps(metadata or {}, ensure_ascii=False, default=str),
                created_at,
            ),
        )
        return {
            "id": lineage_id,
            "tenant_id": tenant_id,
            "child_type": child_type,
            "child_id": child_id,
            "parent_type": parent_type,
            "parent_id": parent_id,
            "relation": relation,
            "depth": max(1, int(depth)),
            "metadata": dict(metadata or {}),
            "created_at": created_at,
        }

    def list_lineage(
        self,
        tenant_id: str,
        child_type: str,
        child_id: str,
    ) -> list[dict[str, Any]]:
        """Return direct and recursive ancestor lineage edges.

        Each returned edge contains ``relation`` and a cumulative ``depth``
        (direct parent = 1, grandparent = 2, ...).
        """

        results: list[dict[str, Any]] = []
        visited: set[tuple[str, str]] = set()

        def walk(current_type: str, current_id: str, base_depth: int) -> None:
            key = (current_type, current_id)
            if key in visited:
                return
            visited.add(key)
            rows = self.db.fetchall(
                """
                SELECT * FROM lineage
                 WHERE tenant_id = ? AND child_type = ? AND child_id = ?
                 ORDER BY created_at ASC
                """,
                (tenant_id, current_type, current_id),
            )
            for row in rows:
                edge = {
                    "id": row["id"],
                    "tenant_id": row["tenant_id"],
                    "child_type": row["child_type"],
                    "child_id": row["child_id"],
                    "parent_type": row["parent_type"],
                    "parent_id": row["parent_id"],
                    "relation": row["relation"],
                    "depth": base_depth + max(1, int(row.get("depth") or 1)) - 1,
                    "metadata": _json_value(row.get("metadata_json"), {}),
                    "created_at": row.get("created_at"),
                }
                if row["parent_type"] in {"memory", "memory_item"}:
                    edge["memory_id"] = row["parent_id"]
                results.append(edge)
                walk(
                    row["parent_type"],
                    row["parent_id"],
                    base_depth + max(1, int(row.get("depth") or 1)),
                )

        walk(child_type, child_id, 1)
        return results

    # ------------------------------------------------------------------
    # Dedup relations
    # ------------------------------------------------------------------
    def add_dedup_relation(
        self,
        tenant_id: str,
        source_type: str,
        source_id: str,
        candidate_type: str,
        candidate_id: str,
        level: str,
        similarity: float,
        decision: str,
        reviewed_decision: str | None = None,
        review_note: str | None = None,
        metadata: dict[str, Any] | None = None,
        dedup_level: str | None = None,
        time_offset_ms: int | None = None,
        source_segment_range: str | None = None,
        target_segment_range: str | None = None,
        human_review_required: bool | int | None = None,
    ) -> dict[str, Any]:
        relation_id = new_id("dedup")
        now = iso_now()
        note = review_note
        if metadata:
            suffix = json.dumps(metadata, ensure_ascii=False, default=str)
            note = f"{note}\n{suffix}".strip() if note else suffix
        review_flag = (
            int(bool(human_review_required))
            if human_review_required is not None
            else int(decision == "suspected_duplicate")
        )
        self.db.execute(
            """
            INSERT INTO dedup_relation
              (id, tenant_id, source_type, source_id, candidate_type,
               candidate_id, level, dedup_level, similarity, time_offset_ms,
               source_segment_range, target_segment_range, decision,
               human_review_required, reviewed_decision, review_note,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                relation_id,
                tenant_id,
                source_type,
                source_id,
                candidate_type,
                candidate_id,
                level,
                dedup_level or level,
                float(similarity),
                time_offset_ms,
                source_segment_range,
                target_segment_range,
                decision,
                review_flag,
                reviewed_decision,
                note,
                now,
                now,
            ),
        )
        relation = self.get_dedup_relation(relation_id)
        if relation is None:
            raise RuntimeError("failed to create dedup_relation")
        return relation

    def get_dedup_relation(self, relation_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM dedup_relation WHERE id = ?", (relation_id,)
        )
        return dict(row) if row else None

    def review_dedup(
        self,
        relation_id: str,
        decision: str,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        normalized = (decision or "").strip().lower()
        if normalized not in {"keep", "duplicate"}:
            raise ValueError("decision must be 'keep' or 'duplicate'")
        relation = self.get_dedup_relation(relation_id)
        if relation is None:
            return None

        now = iso_now()
        self.db.execute(
            """
            UPDATE dedup_relation
               SET reviewed_decision = ?, review_note = ?,
                   human_review_required = 0, updated_at = ?
             WHERE id = ?
            """,
            (normalized, note, now, relation_id),
        )

        if relation["source_type"] in {"memory", "memory_item"}:
            source = self.get(relation["source_id"])
            if source is not None:
                if normalized == "duplicate":
                    self.update(
                        source.id,
                        status="duplicate",
                        duplicate_of_memory_id=relation["candidate_id"],
                        similarity=float(relation["similarity"]),
                    )
                elif source.status in {"duplicate", "suspected_duplicate"}:
                    self.update(
                        source.id,
                        status="active",
                        duplicate_of_memory_id=None,
                        similarity=None,
                    )
        updated = self.get_dedup_relation(relation_id)
        if updated is None:
            raise RuntimeError("dedup relation disappeared during review")
        return updated

    # ------------------------------------------------------------------
    # Feedback
    # ------------------------------------------------------------------
    def add_feedback(
        self,
        tenant_id: str,
        task_id: str,
        feedback: str,
        memory_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        feedback_id = new_id("memfb")
        created_at = iso_now()
        self.db.execute(
            """
            INSERT INTO memory_feedback
              (id, tenant_id, task_id, memory_id, feedback, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                feedback_id,
                tenant_id,
                task_id,
                memory_id,
                feedback,
                json.dumps(detail or {}, ensure_ascii=False, default=str),
                created_at,
            ),
        )
        return {
            "id": feedback_id,
            "tenant_id": tenant_id,
            "task_id": task_id,
            "memory_id": memory_id,
            "feedback": feedback,
            "detail": dict(detail or {}),
            "created_at": created_at,
        }
