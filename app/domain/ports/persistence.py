from __future__ import annotations

from typing import Any, Protocol, Sequence


class DatabasePort(Protocol):
    def execute(
        self, sql: str, params: Sequence[Any] = (), *, conn: Any | None = None
    ) -> int: ...

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None: ...

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None: ...

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]: ...

    def table_names(self) -> set[str]: ...

    def transaction(self) -> Any: ...


class MemoryStorePort(Protocol):
    def create(self, **kwargs: Any) -> Any: ...

    def get(self, memory_id: str) -> Any | None: ...

    def update(self, memory_id: str, **fields: Any) -> Any: ...

    def touch_access(self, memory_id: str) -> Any | None: ...

    def find_by_hash(
        self,
        tenant_id: str,
        content_hash: str,
        *,
        user_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[Any]: ...

    def list_candidates(
        self,
        tenant_id: str,
        *,
        user_id: str | None = None,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_types: list[str] | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[Any]: ...

    def search_keyword(
        self,
        query: str,
        *,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        canvas_id: str | None = None,
        memory_types: list[str] | None = None,
        limit: int = 50,
    ) -> list[tuple[Any, float]]: ...

    def add_lineage(
        self,
        tenant_id: str,
        child_type: str,
        child_id: str,
        parent_type: str,
        parent_id: str,
        relation: str,
        metadata: dict[str, Any] | None = None,
        depth: int = 1,
    ) -> dict[str, Any]: ...

    def list_lineage(
        self, tenant_id: str, resource_type: str, resource_id: str
    ) -> list[dict[str, Any]]: ...

    def add_dedup_relation(self, **kwargs: Any) -> dict[str, Any]: ...

    def get_dedup_relation(self, relation_id: str) -> dict[str, Any] | None: ...

    def review_dedup(
        self, relation_id: str, decision: str, note: str | None = None
    ) -> dict[str, Any] | None: ...

    def add_feedback(self, **kwargs: Any) -> dict[str, Any]: ...


class TaskRepositoryPort(Protocol):
    def create(self, **kwargs: Any) -> dict[str, Any]: ...

    def get(self, task_id: str) -> dict[str, Any] | None: ...

    def find_idempotent(
        self, tenant_id: str, task_type: str, idempotency_key: str
    ) -> dict[str, Any] | None: ...

    def children(self, parent_task_id: str) -> list[dict[str, Any]]: ...

    def update(self, task_id: str, **kwargs: Any) -> dict[str, Any]: ...

    def recent(self, tenant_id: str, limit: int = 50) -> list[dict[str, Any]]: ...
