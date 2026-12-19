from __future__ import annotations

from typing import Any

from app.core.config.settings import Settings
from app.domain.ports import DatabasePort, VectorStore
from app.infrastructure.persistence.postgres import PostgresDatabase
from app.infrastructure.status import DegradationTracker, safe_reason
from app.infrastructure.vector.pgvector import PgVectorStore
from app.infrastructure.vector.qdrant import QdrantVectorStore, has_qdrant_client
from app.infrastructure.vector.store import JsonVectorStore, SqliteVectorStore


def _qdrant_fallback(
    settings: Settings, db: DatabasePort | Any
) -> tuple[VectorStore, str]:
    if isinstance(db, PostgresDatabase):
        try:
            store = PgVectorStore(db, dimensions=settings.vector_dimensions)
            store.init_schema()
            return store, "pgvector"
        except Exception:
            pass
    return SqliteVectorStore(db), "sqlite"


def build_vector_store(
    settings: Settings,
    db: DatabasePort | Any,
    tracker: DegradationTracker,
) -> VectorStore:
    requested = settings.vector_backend.casefold()
    if requested in {"", "sqlite"}:
        tracker.register("vector_store", requested="sqlite", effective="sqlite")
        return SqliteVectorStore(db)
    if requested == "json":
        tracker.register("vector_store", requested="json", effective="json")
        return JsonVectorStore(settings.vector_path)
    if requested == "pgvector":
        if not isinstance(db, PostgresDatabase):
            tracker.register(
                "vector_store",
                requested="pgvector",
                effective="sqlite",
                degraded=True,
                reason="requires_postgres_database",
            )
            return SqliteVectorStore(db)
        try:
            store = PgVectorStore(db, dimensions=settings.vector_dimensions)
            store.init_schema()
        except Exception as exc:
            tracker.register(
                "vector_store",
                requested="pgvector",
                effective="sqlite",
                degraded=True,
                reason=safe_reason(exc, "pgvector_unavailable"),
            )
            return SqliteVectorStore(db)
        tracker.register(
            "vector_store", requested="pgvector", effective="pgvector"
        )
        return store
    if requested == "qdrant":
        fallback, fallback_name = _qdrant_fallback(settings, db)
        url = (settings.qdrant_url or "").strip()
        if not url:
            tracker.register(
                "vector_store",
                requested="qdrant",
                effective=fallback_name,
                degraded=True,
                reason="missing_config:QDRANT_URL",
            )
            return fallback
        if not has_qdrant_client():
            tracker.register(
                "vector_store",
                requested="qdrant",
                effective=fallback_name,
                degraded=True,
                reason="missing_dependency:qdrant_client",
            )
            return fallback

        def _on_degrade(reason: str) -> None:
            tracker.degrade(
                "vector_store",
                requested="qdrant",
                effective=fallback_name,
                reason=reason,
            )

        try:
            store = QdrantVectorStore(
                url,
                settings.qdrant_api_key,
                collection_name=settings.qdrant_collection,
                dimensions=settings.vector_dimensions,
                fallback=fallback,
                timeout_seconds=settings.qdrant_timeout_seconds,
                on_degrade=_on_degrade,
            )
            store.probe()
        except Exception as exc:
            tracker.register(
                "vector_store",
                requested="qdrant",
                effective=fallback_name,
                degraded=True,
                reason=safe_reason(exc, "qdrant_unavailable"),
            )
            return fallback
        tracker.register(
            "vector_store", requested="qdrant", effective="qdrant"
        )
        return store
    tracker.register(
        "vector_store",
        requested=requested or "unknown",
        effective="sqlite",
        degraded=True,
        reason=f"unsupported_vector_backend:{requested}",
    )
    return SqliteVectorStore(db)


__all__ = ["build_vector_store"]
