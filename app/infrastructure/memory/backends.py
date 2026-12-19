from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.models.memory import MemoryItem, MemorySearchHit
from app.domain.ports.memory import MemoryBackend
from app.domain.ports.vector import VectorStore
from app.infrastructure.persistence.memory_store import MemoryStore


def _is_expired(ttl_at: str | None) -> bool:
    if not ttl_at:
        return False
    try:
        parsed = datetime.fromisoformat(ttl_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed <= datetime.now(timezone.utc)
    except ValueError:
        return False


class LocalMemoryBackend(MemoryBackend):
    """Local V1 fallback using SQLite metadata and a simple vector index."""

    def __init__(self, store: MemoryStore, vector_store: VectorStore) -> None:
        self.store = store
        self.vector_store = vector_store

    def add(self, memory: MemoryItem | dict[str, Any]) -> MemoryItem:
        if isinstance(memory, MemoryItem):
            data = memory.model_dump()
        else:
            data = dict(memory)
        memory_id = data.get("id")
        if memory_id:
            existing = self.store.get(str(memory_id))
            if existing is not None:
                return existing
        allowed = {
            "id",
            "tenant_id",
            "user_id",
            "project_id",
            "canvas_id",
            "memory_type",
            "scope",
            "title",
            "content",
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
            "embedding",
            "keywords",
            "valid_time",
            "transaction_time",
            "superseded_by",
        }
        kwargs = {key: value for key, value in data.items() if key in allowed}
        created = self.store.create(**kwargs)
        if created.status in {"active", "suspected_duplicate"}:
            try:
                self.vector_store.upsert(
                    created.id,
                    created.content,
                    {
                        "tenant_id": created.tenant_id,
                        "user_id": created.user_id,
                        "project_id": created.project_id,
                        "canvas_id": created.canvas_id,
                        "memory_type": created.memory_type,
                        "status": created.status,
                        "valid_time": created.valid_time,
                        "transaction_time": created.transaction_time,
                        "created_at": created.created_at,
                        "updated_at": created.updated_at,
                    },
                )
            except Exception:
                pass
        return created

    def search(
        self, query: str, filters: dict[str, Any] | None, top_k: int
    ) -> list[MemorySearchHit]:
        filters = dict(filters or {})
        tenant_id = str(filters.get("tenant_id") or "")
        user_id = str(filters.get("user_id") or "")
        if not tenant_id or not user_id or not (query or "").strip():
            return []
        project_id = filters.get("project_id")
        canvas_id = filters.get("canvas_id")
        scope = filters.get("scope")
        memory_types = filters.get("memory_type") or filters.get("memory_types")
        if isinstance(memory_types, str):
            memory_types = [memory_types]

        keyword_hits = {
            item.id: score
            for item, score in self.store.search_keyword(
                query,
                tenant_id=tenant_id,
                user_id=user_id,
                project_id=None,
                canvas_id=None,
                memory_types=memory_types,
                limit=max(100, top_k * 20),
            )
        }
        vector_hits = {
            hit.item_id: hit.score
            for hit in self.vector_store.search(
                query,
                top_k=max(100, top_k * 20),
                filters={"tenant_id": tenant_id, "user_id": user_id},
            )
        }
        candidates = self.store.list_candidates(
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=None,
            canvas_id=None,
            memory_types=memory_types,
            status="active",
            limit=1000,
        )
        hits: list[MemorySearchHit] = []
        for item in candidates:
            if _is_expired(item.ttl_at):
                continue
            if project_id is not None and item.project_id not in (None, project_id):
                continue
            if canvas_id is not None and item.canvas_id not in (None, canvas_id):
                continue
            if scope is not None and item.scope != scope:
                continue
            keyword_score = keyword_hits.get(item.id, 0.0)
            vector_score = vector_hits.get(item.id, 0.0)
            if keyword_score <= 0 and vector_score <= 0:
                continue
            score = 0.45 * keyword_score + 0.55 * vector_score
            if vector_score <= 0:
                score = 0.60 * keyword_score
            hits.append(MemorySearchHit(memory=item, score=round(score, 6)))
        hits.sort(key=lambda hit: (hit.score, hit.memory.importance), reverse=True)
        return hits[: max(1, top_k)]

    def get(self, memory_id: str) -> MemoryItem | None:
        return self.store.get(memory_id)

    def update(self, memory_id: str, content: str, **fields: Any) -> MemoryItem:
        return self.store.update(memory_id, content=content, **fields)

    def delete(self, memory_id: str) -> MemoryItem:
        return self.store.update(memory_id, status="forgotten")


def __getattr__(name: str) -> Any:
    """Keep the historical ``backends.Mem0Backend`` import path working."""

    if name == "Mem0Backend":
        from app.infrastructure.memory.mem0_backend import Mem0Backend

        return Mem0Backend
    raise AttributeError(name)
