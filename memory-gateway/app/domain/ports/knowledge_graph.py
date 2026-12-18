"""KnowledgeGraphPort protocol for V4-4 local/graphiti/neo4j backends."""

from __future__ import annotations

from typing import Any, Protocol


class KnowledgeGraphPort(Protocol):
    def upsert_entity(self, **kwargs: Any) -> dict[str, Any]:
        ...

    def upsert_relation(self, **kwargs: Any) -> dict[str, Any]:
        ...

    def search(self, tenant_id: str, **kwargs: Any) -> dict[str, Any]:
        ...


__all__ = ["KnowledgeGraphPort"]
