from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from app.domain.ids import iso_now
from app.domain.models.vector import VectorHit
from app.domain.ports import DatabasePort, VectorStore


def _embed_text(text: str, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    normalized = (text or "").strip().lower()
    tokens = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", normalized)
    for block in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
        tokens.extend(block[index : index + 2] for index in range(len(block) - 1))
    for token in tokens:
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dimensions
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [round(value / norm, 8) for value in vector]


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return {}
    return {}


class PgVectorStore(VectorStore):
    """pgvector-backed ``VectorStore`` using the shared ``vector_index`` table."""

    _COLUMN_FILTERS = {
        "tenant_id",
        "user_id",
        "project_id",
        "canvas_id",
        "memory_type",
    }
    _TIME_COLUMNS = {"created_at", "updated_at"}

    def __init__(self, db: DatabasePort, *, dimensions: int = 96) -> None:
        self.db = db
        self.dimensions = max(1, int(dimensions or 96))

    def init_schema(self) -> None:
        self.db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        self.db.execute(
            f"ALTER TABLE vector_index ADD COLUMN IF NOT EXISTS "
            f"embedding vector({self.dimensions})"
        )
        self.db.execute(
            "ALTER TABLE vector_index ADD COLUMN IF NOT EXISTS created_at TEXT"
        )

    def embed(self, text: str) -> list[float]:
        return _embed_text(text, self.dimensions)

    @staticmethod
    def _vector_literal(values: list[float]) -> str:
        return "[" + ",".join(f"{value:.8f}" for value in values) + "]"

    def _where(
        self, filters: dict[str, Any] | None
    ) -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        data = dict(filters or {})

        time_range = data.pop("time_range", None)
        for key, value in data.items():
            if value is None:
                continue
            if key == "memory_types":
                values = value if isinstance(value, (list, tuple, set)) else [value]
                values = [item for item in values if item is not None]
                if not values:
                    continue
                placeholders = ", ".join("?" for _ in values)
                clauses.append(f"memory_type IN ({placeholders})")
                params.extend(values)
                continue
            if key == "memory_type":
                if isinstance(value, (list, tuple, set)):
                    values = [item for item in value if item is not None]
                    if not values:
                        continue
                    placeholders = ", ".join("?" for _ in values)
                    clauses.append(f"memory_type IN ({placeholders})")
                    params.extend(values)
                else:
                    clauses.append("memory_type = ?")
                    params.append(value)
                continue
            if key in self._COLUMN_FILTERS:
                clauses.append(f"{key} = ?")
                params.append(value)
                continue
            # Extra metadata filters are supported without interpolating keys.
            clauses.append("metadata_json::jsonb ->> ? = ?")
            params.extend([key, str(value)])

        start: Any = None
        end: Any = None
        field = "updated_at"
        if isinstance(time_range, dict):
            field = str(time_range.get("field") or "updated_at").rsplit(".", 1)[-1]
            start = time_range.get(
                "start", time_range.get("from", time_range.get("gte"))
            )
            end = time_range.get("end", time_range.get("to", time_range.get("lte")))
        elif isinstance(time_range, (list, tuple)) and len(time_range) == 2:
            start, end = time_range
        elif isinstance(time_range, str) and time_range.strip():
            start = time_range.strip()
        if time_range is not None and field not in self._TIME_COLUMNS:
            raise ValueError(
                "time_range field must be one of: created_at, updated_at"
            )
        if start is not None:
            clauses.append(f"{field} >= ?")
            params.append(start)
        if end is not None:
            clauses.append(f"{field} <= ?")
            params.append(end)
        return clauses, params

    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict[str, Any] | None = None,
        vector: list[float] | None = None,
    ) -> None:
        metadata = dict(metadata or {})
        vector = list(vector) if vector is not None else self.embed(text)
        vector_json = json.dumps(vector)
        vector_literal = self._vector_literal(vector)
        now = iso_now()
        self.db.execute(
            """
            INSERT INTO vector_index
              (id, tenant_id, user_id, project_id, canvas_id, memory_type,
               text, vector_json, embedding, metadata_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?::vector, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              tenant_id = EXCLUDED.tenant_id,
              user_id = EXCLUDED.user_id,
              project_id = EXCLUDED.project_id,
              canvas_id = EXCLUDED.canvas_id,
              memory_type = EXCLUDED.memory_type,
              text = EXCLUDED.text,
              vector_json = EXCLUDED.vector_json,
              embedding = EXCLUDED.embedding,
              metadata_json = EXCLUDED.metadata_json,
              updated_at = EXCLUDED.updated_at
            """,
            (
                item_id,
                metadata.get("tenant_id"),
                metadata.get("user_id"),
                metadata.get("project_id"),
                metadata.get("canvas_id"),
                metadata.get("memory_type"),
                text,
                vector_json,
                vector_literal,
                json.dumps(metadata, ensure_ascii=False, default=str),
                metadata.get("created_at") or now,
                metadata.get("updated_at") or now,
            ),
        )

    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        where, where_params = self._where(filters)
        raw_vector = list(query_vector) if query_vector is not None else self.embed(query_text)
        query_vector = self._vector_literal(raw_vector)
        where.append("embedding IS NOT NULL")
        sql = f"""
            SELECT id, text, metadata_json,
                   1 - (embedding <=> ?::vector) AS score
              FROM vector_index
             WHERE {' AND '.join(where)}
             ORDER BY embedding <=> ?::vector
             LIMIT ?
        """
        rows = self.db.fetchall(
            sql,
            [query_vector, *where_params, query_vector, max(1, int(top_k))],
        )
        hits: list[VectorHit] = []
        for row in rows:
            score = row.get("score")
            try:
                normalized_score = max(-1.0, min(1.0, float(score)))
            except (TypeError, ValueError):
                normalized_score = 0.0
            hits.append(
                VectorHit(
                    item_id=str(row["id"]),
                    score=round(normalized_score, 6),
                    metadata=_json_object(row.get("metadata_json")),
                    text=str(row.get("text") or ""),
                )
            )
        return hits

    def filter_search(
        self, filters: dict | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        where, params = self._where(filters)
        where_clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.fetchall(
            f"""
            SELECT id, text, metadata_json
              FROM vector_index
              {where_clause}
             ORDER BY updated_at DESC
             LIMIT ?
            """,
            [*params, max(1, int(top_k))],
        )
        return [
            VectorHit(
                item_id=str(row["id"]),
                score=1.0,
                metadata=_json_object(row.get("metadata_json")),
                text=str(row.get("text") or ""),
            )
            for row in rows
        ]

    def delete(self, item_id: str) -> None:
        self.db.execute("DELETE FROM vector_index WHERE id = ?", (item_id,))


__all__ = ["PgVectorStore"]
