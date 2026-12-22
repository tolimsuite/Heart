from __future__ import annotations

from pathlib import Path
from typing import Any

from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.postgres import (
    PostgresDatabase,
    PostgresUnavailable,
)
from app.infrastructure.status import DegradationTracker, fail_closed_backends, safe_reason


def build_database(settings: Settings, tracker: DegradationTracker) -> Any:
    requested = "postgresql" if settings.db_url else "sqlite"
    if requested == "sqlite":
        tracker.register("database", requested="sqlite", effective="sqlite")
        return Database(settings.db_path)

    schema_path = Path(settings.base_dir) / "migrations" / "001_v2_3_postgres.sql"
    try:
        db = PostgresDatabase(
            settings.db_url or "",
            schema_path=schema_path,
            connect_timeout_seconds=settings.db_connect_timeout_seconds,
        )
        db.init_schema()
    except Exception as exc:
        reason = (
            exc.reason
            if isinstance(exc, PostgresUnavailable)
            else safe_reason(exc, "postgres_unavailable")
        )
        if fail_closed_backends(settings):
            tracker.register(
                "database",
                requested="postgresql",
                effective="unavailable",
                degraded=True,
                reason=reason,
            )
            raise RuntimeError("production database unavailable") from exc
        tracker.register(
            "database",
            requested="postgresql",
            effective="sqlite",
            degraded=True,
            reason=reason,
        )
        return Database(settings.db_path)

    tracker.register("database", requested="postgresql", effective="postgresql")
    return db


__all__ = ["build_database"]
