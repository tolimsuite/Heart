from __future__ import annotations

from typing import Any


class MemoryVectorReconciler:
    """Rebuilds active memory projections and removes stale vector entries."""

    def __init__(self, store: Any, vector_store: Any) -> None:
        self.store = store
        self.vector_store = vector_store

    def reconcile(self, tenant_id: str, *, limit: int = 500) -> dict[str, Any]:
        effective_limit = max(1, min(int(limit or 500), 2000))
        db = getattr(self.store, "db", None)
        if db is None:
            raise RuntimeError("memory store does not expose a database for reconciliation")
        rows = db.fetchall(
            "SELECT id, tenant_id, user_id, project_id, canvas_id, memory_type, "
            "scope, title, content, importance, confidence, ttl_at, source_type, "
            "source_id, duplicate_of_memory_id, similarity, metadata_json, "
            "created_at, updated_at, valid_time, transaction_time "
            "FROM memory_item WHERE tenant_id = ? AND status = 'active' "
            "ORDER BY updated_at DESC LIMIT ?",
            (tenant_id, effective_limit),
        )
        import json as _json

        class _Item:
            def __init__(self, row: dict[str, Any]) -> None:
                self.id = str(row["id"])
                self.tenant_id = row.get("tenant_id")
                self.user_id = row.get("user_id")
                self.project_id = row.get("project_id")
                self.canvas_id = row.get("canvas_id")
                self.memory_type = row.get("memory_type")
                self.scope = row.get("scope")
                self.title = row.get("title")
                self.content = row.get("content") or ""
                self.status = "active"
                self.created_at = row.get("created_at")
                self.updated_at = row.get("updated_at")
                self.valid_time = row.get("valid_time")
                self.transaction_time = row.get("transaction_time")
                try:
                    value = _json.loads(row.get("metadata_json") or "{}")
                    self.metadata = value if isinstance(value, dict) else {}
                except (TypeError, ValueError):
                    self.metadata = {}

        items = [_Item(dict(row)) for row in rows]
        active_ids = {str(item.id) for item in items}
        existing = self.vector_store.filter_search(
            {"tenant_id": tenant_id}, top_k=effective_limit
        )
        indexed_ids = {str(hit.item_id) for hit in existing}
        missing = sorted(active_ids - indexed_ids)
        stale = sorted(indexed_ids - active_ids)
        entries_by_id = {str(item.id): item for item in items}
        rebuilt = 0
        for missing_id in missing:
            item = entries_by_id[missing_id]
            self._upsert_item(item, tenant_id)
            rebuilt += 1
        removed = 0
        for stale_id in stale:
            self.vector_store.delete(stale_id)
            removed += 1
        if rebuilt == 0 and removed == 0:
            for item in items:
                self._upsert_item(item, tenant_id)
        return {
            "tenant_id": tenant_id,
            "active_memories": len(items),
            "indexed_before": len(indexed_ids),
            "rebuilt": rebuilt,
            "removed_stale": removed,
            "missing_ids": missing,
            "stale_ids": stale,
        }

    def _upsert_item(self, item: Any, tenant_id: str) -> None:
        metadata = getattr(item, "metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        self.vector_store.upsert(
            item.id,
            item.content,
            {
                "tenant_id": tenant_id,
                "user_id": item.user_id,
                "project_id": item.project_id,
                "canvas_id": item.canvas_id,
                "memory_type": item.memory_type,
                "status": item.status,
                "title": item.title,
                "valid_time": getattr(item, "valid_time", None),
                "transaction_time": getattr(item, "transaction_time", None),
                "created_at": getattr(item, "created_at", None),
                "updated_at": getattr(item, "updated_at", None),
            },
        )


__all__ = ["MemoryVectorReconciler"]
