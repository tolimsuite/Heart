"""V4-4 knowledge graph local fallback + graphiti/neo4j optional placeholder."""

from __future__ import annotations

import importlib.util
import json
from typing import Any, Mapping

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id


class KnowledgeGraphService:
    def __init__(self, db: Any, settings: Any, *, audit: Any | None = None, metrics: Any | None = None) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.enabled = bool(getattr(settings, "knowledge_graph_enabled", False))
        self.requested = str(getattr(settings, "knowledge_graph_backend", "local") or "local").strip().casefold()
        self.backend = "disabled" if not self.enabled else "local"
        self.degraded = False
        self.degradation_reason: str | None = None
        if self.enabled and self.requested != "local":
            if self.requested == "graphiti":
                if not getattr(settings, "graphiti_endpoint", None) or not getattr(settings, "graphiti_api_key", None):
                    self.degraded, self.degradation_reason = True, "missing_config:graphiti"
                elif importlib.util.find_spec("graphiti") is None:
                    self.degraded, self.degradation_reason = True, "missing_dependency:graphiti"
                else:
                    self.degraded, self.degradation_reason = True, "graphiti_adapter_placeholder"
            elif self.requested == "neo4j":
                if not getattr(settings, "neo4j_url", None):
                    self.degraded, self.degradation_reason = True, "missing_config:neo4j"
                elif importlib.util.find_spec("neo4j") is None:
                    self.degraded, self.degradation_reason = True, "missing_dependency:neo4j"
                else:
                    self.degraded, self.degradation_reason = True, "neo4j_adapter_placeholder"
            else:
                self.degraded, self.degradation_reason = True, f"unsupported_knowledge_graph_backend:{self.requested}"

    def info(self) -> dict[str, Any]:
        return {
            "requested": self.requested if self.enabled else "disabled",
            "effective": self.backend,
            "degraded": self.degraded,
            "reason": self.degradation_reason,
            "enabled": self.enabled,
        }

    @staticmethod
    def _entity_public(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            props = json.loads(row.get("properties_json") or "{}")
        except (TypeError, ValueError):
            props = {}
        return {
            "id": row["id"],
            "entity_id": row["id"],
            "tenant_id": row.get("tenant_id"),
            "name": row.get("name"),
            "entity_type": row.get("entity_type"),
            "description": row.get("description") or "",
            "properties": props if isinstance(props, dict) else {},
            "project_id": row.get("project_id"),
            "canvas_id": row.get("canvas_id"),
            "memory_id": row.get("memory_id"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    @staticmethod
    def _relation_public(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            props = json.loads(row.get("properties_json") or "{}")
        except (TypeError, ValueError):
            props = {}
        return {
            "id": row["id"],
            "relation_id": row["id"],
            "tenant_id": row.get("tenant_id"),
            "source_entity_id": row.get("source_entity_id"),
            "target_entity_id": row.get("target_entity_id"),
            "relation_type": row.get("relation_type"),
            "weight": float(row.get("weight") or 1.0),
            "properties": props if isinstance(props, dict) else {},
            "memory_id": row.get("memory_id"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def _disabled(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "backend": self.backend,
            "degraded": self.degraded,
            "degradation_reason": self.degradation_reason,
            "reason": "knowledge_graph_disabled",
        }

    def upsert_entity(
        self,
        *,
        tenant_id: str,
        name: str,
        entity_type: str = "thing",
        description: str = "",
        properties: Mapping[str, Any] | None = None,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {**self._disabled(), "created": False, "entity": None}
        clean_name = str(name or "").strip()
        clean_type = str(entity_type or "thing").strip() or "thing"
        if not clean_name:
            raise ValidationError("entity name is required")
        now = iso_now()
        props_json = json.dumps(dict(properties or {}), ensure_ascii=False, default=str)
        row = self.db.fetchone(
            "SELECT * FROM kg_entity WHERE tenant_id = ? AND name = ? AND entity_type = ?",
            (tenant_id, clean_name, clean_type),
        )
        if row:
            self.db.execute(
                "UPDATE kg_entity SET description = ?, properties_json = ?, project_id = COALESCE(?, project_id), "
                "canvas_id = COALESCE(?, canvas_id), memory_id = COALESCE(?, memory_id), updated_at = ? WHERE id = ?",
                (description, props_json, project_id, canvas_id, memory_id, now, row["id"]),
            )
            entity_id = row["id"]
            created = False
        else:
            entity_id = new_id("kgent")
            self.db.execute(
                """
                INSERT INTO kg_entity
                  (id, tenant_id, name, entity_type, description, properties_json,
                   project_id, canvas_id, memory_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entity_id, tenant_id, clean_name, clean_type, description, props_json,
                 project_id, canvas_id, memory_id, now, now),
            )
            created = True
        row = self.db.fetchone("SELECT * FROM kg_entity WHERE id = ?", (entity_id,))
        if self.audit is not None:
            try:
                self.audit.log(
                    "knowledge_graph.entity.upserted", tenant_id=tenant_id, user_id="knowledge-graph",
                    trace_id=entity_id, resource_type="kg_entity", resource_id=entity_id, detail={"entity_type": clean_type},
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("knowledge_graph.entity.upserted")
            except Exception:
                pass
        return {"enabled": True, "created": created, "entity": self._entity_public(row or {}), "degraded": self.degraded, "backend": self.backend}

    def _resolve_entity_id(self, tenant_id: str, value: str | None, entity_type: str = "thing") -> str | None:
        if not value:
            return None
        txt = str(value).strip()
        if not txt:
            return None
        row = self.db.fetchone("SELECT id FROM kg_entity WHERE tenant_id = ? AND id = ?", (tenant_id, txt))
        if row:
            return str(row["id"])
        row = self.db.fetchone(
            "SELECT id FROM kg_entity WHERE tenant_id = ? AND name = ? ORDER BY created_at LIMIT 1",
            (tenant_id, txt),
        )
        if row:
            return str(row["id"])
        created = self.upsert_entity(tenant_id=tenant_id, name=txt, entity_type=entity_type)
        entity = created.get("entity") or {}
        return str(entity.get("id")) if entity.get("id") else None

    def upsert_relation(
        self,
        *,
        tenant_id: str,
        source_entity_id: str | None = None,
        target_entity_id: str | None = None,
        source: str | None = None,
        target: str | None = None,
        relation_type: str = "related_to",
        weight: float = 1.0,
        properties: Mapping[str, Any] | None = None,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {**self._disabled(), "created": False, "relation": None}
        source_id = self._resolve_entity_id(tenant_id, source_entity_id or source)
        target_id = self._resolve_entity_id(tenant_id, target_entity_id or target)
        if not source_id or not target_id:
            raise ValidationError("source and target entities are required")
        rel_type = str(relation_type or "related_to").strip() or "related_to"
        now = iso_now()
        props_json = json.dumps(dict(properties or {}), ensure_ascii=False, default=str)
        existing = self.db.fetchone(
            "SELECT * FROM kg_relation WHERE tenant_id = ? AND source_entity_id = ? "
            "AND target_entity_id = ? AND relation_type = ?",
            (tenant_id, source_id, target_id, rel_type),
        )
        if existing:
            self.db.execute(
                "UPDATE kg_relation SET weight = ?, properties_json = ?, memory_id = COALESCE(?, memory_id), "
                "updated_at = ? WHERE id = ?",
                (float(weight), props_json, memory_id, now, existing["id"]),
            )
            relation_id = existing["id"]
            created = False
        else:
            relation_id = new_id("kgrel")
            self.db.execute(
                """
                INSERT INTO kg_relation
                  (id, tenant_id, source_entity_id, target_entity_id, relation_type,
                   weight, properties_json, memory_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (relation_id, tenant_id, source_id, target_id, rel_type, float(weight),
                 props_json, memory_id, now, now),
            )
            created = True
        row = self.db.fetchone("SELECT * FROM kg_relation WHERE id = ?", (relation_id,))
        if self.audit is not None:
            try:
                self.audit.log(
                    "knowledge_graph.relation.upserted", tenant_id=tenant_id, user_id="knowledge-graph",
                    trace_id=relation_id, resource_type="kg_relation", resource_id=relation_id,
                    detail={"relation_type": rel_type},
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("knowledge_graph.relation.upserted")
            except Exception:
                pass
        return {"enabled": True, "created": created, "relation": self._relation_public(row or {}), "degraded": self.degraded, "backend": self.backend}

    def neighbors(
        self,
        tenant_id: str,
        entity_id: str,
        *,
        depth: int = 1,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Return a bounded tenant-scoped entity neighborhood (1-3 hops)."""

        max_depth = max(1, min(int(depth or 1), 3))
        max_items = max(1, min(int(limit or 100), 500))
        if not self.enabled:
            return {
                **self._disabled(),
                "tenant_id": tenant_id,
                "root_entity_id": entity_id,
                "depth": max_depth,
                "count": 0,
                "entity_count": 0,
                "relation_count": 0,
                "entities": [],
                "relations": [],
            }
        root = self.db.fetchone(
            "SELECT * FROM kg_entity WHERE tenant_id = ? AND id = ?",
            (tenant_id, str(entity_id)),
        )
        if root is None:
            root = self.db.fetchone(
                "SELECT * FROM kg_entity WHERE tenant_id = ? AND name = ?",
                (tenant_id, str(entity_id)),
            )
        if root is None:
            raise NotFoundError("knowledge graph entity not found")
        visited: set[str] = {str(root["id"])}
        frontier = set(visited)
        relation_rows: list[Mapping[str, Any]] = []
        relation_ids: set[str] = set()
        for _ in range(max_depth):
            if not frontier or len(relation_rows) >= max_items:
                break
            marks = ",".join("?" for _ in frontier)
            rows = self.db.fetchall(
                "SELECT * FROM kg_relation WHERE tenant_id = ? AND "
                f"(source_entity_id IN ({marks}) OR target_entity_id IN ({marks})) "
                "ORDER BY weight DESC, updated_at DESC LIMIT ?",
                [tenant_id, *frontier, *frontier, max_items],
            )
            next_frontier: set[str] = set()
            for row in rows:
                relation_id = str(row.get("id") or "")
                if relation_id and relation_id not in relation_ids:
                    relation_ids.add(relation_id)
                    relation_rows.append(row)
                for key in ("source_entity_id", "target_entity_id"):
                    neighbor = str(row.get(key) or "")
                    if neighbor and neighbor not in visited:
                        visited.add(neighbor)
                        next_frontier.add(neighbor)
            frontier = next_frontier
        entity_ids = list(visited)[:max_items]
        entities: list[dict[str, Any]] = []
        if entity_ids:
            marks = ",".join("?" for _ in entity_ids)
            rows = self.db.fetchall(
                f"SELECT * FROM kg_entity WHERE tenant_id = ? AND id IN ({marks})",
                [tenant_id, *entity_ids],
            )
            entities = [self._entity_public(row) for row in rows]
        relations = [self._relation_public(row) for row in relation_rows[:max_items]]
        return {
            "enabled": True,
            "tenant_id": tenant_id,
            "backend": self.backend,
            "degraded": self.degraded,
            "degradation_reason": self.degradation_reason,
            "root_entity_id": str(root["id"]),
            "depth": max_depth,
            "count": len(entities) + len(relations),
            "entity_count": len(entities),
            "relation_count": len(relations),
            "entities": entities,
            "relations": relations,
        }

    def search(
        self,
        tenant_id: str,
        *,
        query: str | None = None,
        entity_type: str | None = None,
        relation_type: str | None = None,
        entity_name: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        max_items = max(1, min(int(limit or 50), 500))
        if not self.enabled:
            return {**self._disabled(), "tenant_id": tenant_id, "count": 0, "entities": [], "relations": []}
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if query:
            conditions.append("(name LIKE ? OR description LIKE ? OR entity_type LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like, like])
        if entity_type:
            conditions.append("entity_type = ?")
            params.append(str(entity_type))
        if entity_name:
            conditions.append("name = ?")
            params.append(str(entity_name))
        entity_rows = self.db.fetchall(
            "SELECT * FROM kg_entity WHERE " + " AND ".join(conditions)
            + " ORDER BY updated_at DESC LIMIT ?", [*params, max_items],
        )
        rel_conditions = ["r.tenant_id = ?"]
        rel_params: list[Any] = [tenant_id]
        if relation_type:
            rel_conditions.append("r.relation_type = ?")
            rel_params.append(str(relation_type))
        if entity_name or query:
            needle = entity_name or query
            rel_conditions.append(
                "(s.name LIKE ? OR t.name LIKE ? OR r.relation_type LIKE ? OR r.properties_json LIKE ?)"
            )
            like = f"%{needle}%"
            rel_params.extend([like, like, like, like])
        rel_rows = self.db.fetchall(
            "SELECT r.* FROM kg_relation r LEFT JOIN kg_entity s ON s.id = r.source_entity_id "
            "LEFT JOIN kg_entity t ON t.id = r.target_entity_id WHERE "
            + " AND ".join(rel_conditions)
            + " ORDER BY r.updated_at DESC LIMIT ?",
            [*rel_params, max_items],
        )
        entities = [self._entity_public(row) for row in entity_rows]
        relations = [self._relation_public(row) for row in rel_rows]
        return {
            "enabled": True,
            "tenant_id": tenant_id,
            "backend": self.backend,
            "degraded": self.degraded,
            "degradation_reason": self.degradation_reason,
            "count": len(entities) + len(relations),
            "entity_count": len(entities),
            "relation_count": len(relations),
            "entities": entities,
            "relations": relations,
        }

    def filter_memory_ids(
        self,
        tenant_id: str,
        *,
        entity_name: str | None = None,
        entity_type: str | None = None,
        relation_type: str | None = None,
        query: str | None = None,
    ) -> set[str]:
        if not self.enabled:
            return set()
        result = self.search(
            tenant_id,
            query=query,
            entity_type=entity_type,
            relation_type=relation_type,
            entity_name=entity_name,
            limit=500,
        )
        ids: set[str] = set()
        for item in result.get("entities", []) + result.get("relations", []):
            if item.get("memory_id"):
                ids.add(str(item["memory_id"]))
        return ids

    def metrics_summary(self) -> dict[str, Any]:
        try:
            entities = int((self.db.fetchone("SELECT COUNT(*) AS n FROM kg_entity") or {}).get("n") or 0)
            relations = int((self.db.fetchone("SELECT COUNT(*) AS n FROM kg_relation") or {}).get("n") or 0)
        except Exception:
            entities, relations = 0, 0
        return {"entities": entities, "relations": relations, "enabled": self.enabled, "degraded": self.degraded}


__all__ = ["KnowledgeGraphService"]
