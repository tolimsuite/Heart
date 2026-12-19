"""Repeatable PostgreSQL migration runner for the optional production database."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"


@dataclass(frozen=True)
class MigrationResult:
    """Result of one idempotent migration run."""

    applied: tuple[str, ...]
    skipped: tuple[str, ...]

    def as_dict(self) -> dict[str, list[str]]:
        return {"applied": list(self.applied), "skipped": list(self.skipped)}


def list_migration_files(migrations_dir: str | Path | None = None) -> list[Path]:
    """Return numbered PostgreSQL migration files in deterministic order."""

    directory = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    files = sorted(
        path
        for path in directory.glob("[0-9][0-9][0-9]_*.sql")
        if path.is_file()
    )
    if not files:
        raise FileNotFoundError(f"no numbered SQL migrations found in {directory}")
    return files


def _applied_versions(conn: Any) -> set[str]:
    rows = conn.execute("SELECT version FROM schema_migration").fetchall()
    return {str(row[0]) for row in rows}


def apply_postgres_migrations(
    database_url: str,
    migrations_dir: str | Path | None = None,
    *,
    connect_timeout_seconds: int = 5,
) -> MigrationResult:
    """Apply pending numbered migrations once and persist their versions.

    The SQL files are idempotent; the runner tracks each file stem in
    ``schema_migration`` and runs all pending files in one transaction. The
    optional psycopg dependency is imported lazily so the default SQLite path
    never needs it.
    """

    url = str(database_url or "").strip()
    if not url:
        raise ValueError("database_url is required for PostgreSQL migrations")
    files = list_migration_files(migrations_dir)
    versions = [path.stem for path in files]
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise RuntimeError(
            "psycopg is required for PostgreSQL migrations; install '.[v2_3]'"
        ) from exc

    applied: list[str] = []
    skipped: list[str] = []
    current_version: str | None = None
    try:
        with psycopg.connect(
            url, autocommit=True, connect_timeout=max(1, int(connect_timeout_seconds))
        ) as conn:
            with conn.transaction():
                exists = conn.execute(
                    "SELECT to_regclass('schema_migration')"
                ).fetchone()
                if exists is None or exists[0] is None:
                    # 001 creates schema_migration and is safe to re-run.
                    current_version = files[0].stem
                    conn.execute(files[0].read_text(encoding="utf-8"))
                    applied.append(files[0].stem)
                    start_index = 1
                else:
                    start_index = 0
                recorded = _applied_versions(conn)
                for path in files[start_index:]:
                    current_version = path.stem
                    if path.stem in recorded:
                        skipped.append(path.stem)
                        continue
                    conn.execute(path.read_text(encoding="utf-8"))
                    # Every file also records itself; this is a defensive
                    # duplicate insert for migrations predating that rule.
                    conn.execute(
                        "INSERT INTO schema_migration (version, applied_at) "
                        "VALUES (%s, CURRENT_TIMESTAMP::text) "
                        "ON CONFLICT (version) DO NOTHING",
                        (path.stem,),
                    )
                    recorded.add(path.stem)
                    applied.append(path.stem)
                missing = [version for version in versions if version not in recorded]
                if missing:
                    raise RuntimeError(
                        "postgres migration version check failed: " + ",".join(missing)
                    )
    except Exception as exc:
        prefix = f"postgres migration failed at {current_version}" if current_version else "postgres migration failed"
        if isinstance(exc, (ValueError, RuntimeError)) and str(exc).startswith("postgres migration"):
            raise
        raise RuntimeError(f"{prefix}: {type(exc).__name__}") from exc
    return MigrationResult(tuple(applied), tuple(skipped))


__all__ = ["DEFAULT_MIGRATIONS_DIR", "MigrationResult", "apply_postgres_migrations", "list_migration_files"]
