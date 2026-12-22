from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from app.domain.models.vector import VectorHit
from app.domain.ports.vector import VectorStore


class JsonVectorStore(VectorStore):
    """A tiny persistent vector index suitable for local V1 usage."""

    def __init__(self, path: Path | str, dimensions: int = 96) -> None:
        self.path = Path(path)
        self.dimensions = dimensions
        self._items: dict[str, dict[str, Any]] = {}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                self._items = json.loads(self.path.read_text("utf-8"))
            except (json.JSONDecodeError, OSError):
                self._items = {}

    def _persist(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, ensure_ascii=False), "utf-8")
        tmp.replace(self.path)

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        normalized = text.strip().lower()
        tokens = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", normalized)
        for block in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
            tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [round(value / norm, 8) for value in vector]

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        if not left or not right:
            return 0.0
        return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right))))

    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        vector: list[float] | None = None,
    ) -> None:
        self._items[item_id] = {
            "text": text,
            "vector": list(vector) if vector is not None else self.embed(text),
            "metadata": metadata or {},
        }
        self._persist()

    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        query_vector = list(query_vector) if query_vector is not None else self.embed(query_text)
        hits: list[VectorHit] = []
        for item_id, item in self._items.items():
            metadata = item.get("metadata", {})
            if filters and any(metadata.get(key) != value for key, value in filters.items()):
                continue
            score = self._cosine(query_vector, item.get("vector", []))
            hits.append(
                VectorHit(
                    item_id=item_id,
                    score=round(score, 6),
                    metadata=metadata,
                    text=item.get("text", ""),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    def filter_search(
        self, filters: dict[str, Any] | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        hits: list[VectorHit] = []
        for item_id, item in self._items.items():
            metadata = item.get("metadata", {})
            if filters and any(metadata.get(key) != value for key, value in filters.items()):
                continue
            hits.append(
                VectorHit(
                    item_id=item_id,
                    score=1.0,
                    metadata=metadata,
                    text=item.get("text", ""),
                )
            )
        return hits[:top_k]

    def delete(self, item_id: str) -> None:
        self._items.pop(item_id, None)
        self._persist()


class SqliteVectorStore(VectorStore):
    """SQLite-backed V1 vector fallback for environments without pgvector."""

    def __init__(self, db: Any, dimensions: int = 96) -> None:
        self.db = db
        self.dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        normalized = text.strip().lower()
        tokens = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", normalized)
        for block in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
            tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [round(value / norm, 8) for value in vector]

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        if not left or not right:
            return 0.0
        return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right))))

    @staticmethod
    def _matches(row: dict[str, Any], filters: dict[str, Any] | None) -> bool:
        if not filters:
            return True
        for key, value in filters.items():
            if key == "time_range":
                start = end = None
                if isinstance(value, dict):
                    start = value.get("start", value.get("from"))
                    end = value.get("end", value.get("to"))
                elif isinstance(value, (list, tuple)) and len(value) == 2:
                    start, end = value
                updated_at = str(row.get("updated_at") or "").replace("T", " ")
                if start is not None and updated_at < str(start).replace("T", " "):
                    return False
                if end is not None and updated_at > str(end).replace("T", " "):
                    return False
                continue
            if key == "memory_types":
                values = value if isinstance(value, (list, tuple, set)) else [value]
                if row.get("memory_type") not in values:
                    return False
                continue
            if key in {"tenant_id", "user_id", "project_id", "canvas_id", "memory_type"}:
                if row.get(key) != value:
                    return False
            else:
                metadata = json.loads(row.get("metadata_json") or "{}")
                if metadata.get(key) != value:
                    return False
        return True

    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        vector: list[float] | None = None,
    ) -> None:
        metadata = metadata or {}
        self.db.execute(
            """
            INSERT INTO vector_index
              (id, tenant_id, user_id, project_id, canvas_id, memory_type,
               text, vector_json, metadata_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            ON CONFLICT(id) DO UPDATE SET
              tenant_id = excluded.tenant_id,
              user_id = excluded.user_id,
              project_id = excluded.project_id,
              canvas_id = excluded.canvas_id,
              memory_type = excluded.memory_type,
              text = excluded.text,
              vector_json = excluded.vector_json,
              metadata_json = excluded.metadata_json,
              updated_at = datetime('now')
            """,
            (
                item_id,
                metadata.get("tenant_id"),
                metadata.get("user_id"),
                metadata.get("project_id"),
                metadata.get("canvas_id"),
                metadata.get("memory_type"),
                text,
                json.dumps(list(vector) if vector is not None else self.embed(text)),
                json.dumps(metadata, ensure_ascii=False, default=str),
            ),
        )

    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        query_vector = list(query_vector) if query_vector is not None else self.embed(query_text)
        rows = self.db.fetchall("SELECT * FROM vector_index")
        hits: list[VectorHit] = []
        for row in rows:
            if not self._matches(row, filters):
                continue
            vector = json.loads(row.get("vector_json") or "[]")
            hits.append(
                VectorHit(
                    item_id=row["id"],
                    score=round(self._cosine(query_vector, vector), 6),
                    metadata=json.loads(row.get("metadata_json") or "{}"),
                    text=row.get("text", ""),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_k]

    def filter_search(
        self, filters: dict[str, Any] | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        rows = self.db.fetchall("SELECT * FROM vector_index")
        hits = [
            VectorHit(
                item_id=row["id"],
                score=1.0,
                metadata=json.loads(row.get("metadata_json") or "{}"),
                text=row.get("text", ""),
            )
            for row in rows
            if self._matches(row, filters)
        ]
        return hits[:top_k]

    def delete(self, item_id: str) -> None:
        self.db.execute("DELETE FROM vector_index WHERE id = ?", (item_id,))
