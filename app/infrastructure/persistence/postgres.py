from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from app.infrastructure.persistence.database import SCHEMA_SQL


class PostgresUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_PRIMARY_KEYS: dict[str, str] = {
    "tenant": "id",
    "user": "id",
    "video_source": "id",
    "task_run": "id",
    "generation_task": "task_id",
    "prompt_enhancement_run": "id",
    "product_harness_profile": "id",
    "quality_evaluation": "id",
    "video_decomposition": "task_id",
    "segment": "id",
    "artifact": "id",
    "vector_index": "id",
    "memory_item": "id",
    "memory_candidate": "id",
    "memory_write_event": "id",
    "provider_callback_receipt": "id",
    "lineage": "id",
    "dedup_relation": "id",
    "memory_feedback": "id",
    "audit_log": "id",
    "outbox_message": "id",
}


def _rewrite_insert_or_replace(sql: str) -> str:
    match = re.match(
        r"\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([A-Za-z0-9_]+)\s*"
        r"\((.*?)\)\s*VALUES\s*\((.*?)\)\s*;?\s*$",
        sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return sql
    table, columns_blob, values_blob = match.groups()
    primary_key = _PRIMARY_KEYS.get(table.casefold())
    if not primary_key:
        raise PostgresUnavailable(f"unsupported_insert_or_replace:{table}")
    columns = [column.strip() for column in columns_blob.split(",") if column.strip()]
    assignments = [
        f"{column} = EXCLUDED.{column}"
        for column in columns
        if column.casefold() != primary_key.casefold()
    ]
    conflict = (
        f"DO UPDATE SET {', '.join(assignments)}" if assignments else "DO NOTHING"
    )
    return (
        f"INSERT INTO {table} ({columns_blob}) VALUES ({values_blob}) "
        f"ON CONFLICT ({primary_key}) {conflict}"
    )


def _rewrite_insert_or_ignore(sql: str) -> str:
    if not re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO\b", sql, re.IGNORECASE):
        return sql
    rewritten = re.sub(
        r"^\s*INSERT\s+OR\s+IGNORE\s+INTO",
        "INSERT INTO",
        sql,
        count=1,
        flags=re.IGNORECASE,
    )
    if re.search(r"\bON\s+CONFLICT\b", rewritten, re.IGNORECASE):
        return rewritten
    stripped = rewritten.rstrip()
    if stripped.endswith(";"):
        return stripped[:-1].rstrip() + " ON CONFLICT DO NOTHING;"
    return stripped + " ON CONFLICT DO NOTHING"


def _replace_placeholders(sql: str) -> str:
    result: list[str] = []
    in_single_quote = False
    index = 0
    while index < len(sql):
        char = sql[index]
        if char == "'":
            result.append(char)
            if in_single_quote and index + 1 < len(sql) and sql[index + 1] == "'":
                result.append("'")
                index += 2
                continue
            in_single_quote = not in_single_quote
        elif char == "?" and not in_single_quote:
            result.append("%s")
        else:
            result.append(char)
        index += 1
    return "".join(result)


def translate_sql(sql: str) -> str:
    """Translate the SQLite-shaped SQL used by the application to PostgreSQL."""

    translated = _rewrite_insert_or_replace(sql)
    translated = _rewrite_insert_or_ignore(translated)
    translated = re.sub(
        r"datetime\s*\(\s*'now'\s*\)",
        "(CURRENT_TIMESTAMP::text)",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(r"\browid\b", "id", translated, flags=re.IGNORECASE)
    translated = re.sub(
        r"\b(FROM|JOIN|INTO|UPDATE|TABLE)\s+user\b",
        r'\1 "user"',
        translated,
        flags=re.IGNORECASE,
    )
    return _replace_placeholders(translated)


def build_postgres_schema_sql() -> str:
    """Derive the PostgreSQL core schema from the frozen SQLite DDL."""

    schema = SCHEMA_SQL.replace("PRAGMA journal_mode = WAL;", "")
    schema = re.sub(r"\bREAL\b", "DOUBLE PRECISION", schema, flags=re.IGNORECASE)
    schema = re.sub(
        r"(CREATE TABLE IF NOT EXISTS model_registry_override\b.*?payload_json\s+)TEXT(\s+NOT NULL)",
        r"\1JSONB\2",
        schema,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    schema = re.sub(
        r"CREATE TABLE IF NOT EXISTS user\b",
        'CREATE TABLE IF NOT EXISTS "user"',
        schema,
        flags=re.IGNORECASE,
    )
    schema = re.sub(
        r"(CREATE TABLE IF NOT EXISTS model_registry_change\b.*?revision\s+)INTEGER PRIMARY KEY AUTOINCREMENT",
        r"\1BIGSERIAL PRIMARY KEY",
        schema,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    schema = schema.rstrip().rstrip(";")
    return (
        schema
        + ";\n\n"
        + """
CREATE TABLE IF NOT EXISTS schema_migration (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

INSERT INTO schema_migration (version, applied_at)
VALUES ('001_v2_3_postgres', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
"""
    )


def _default_connect_factory(url: str, timeout_seconds: int) -> Any:
    try:
        import psycopg
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise PostgresUnavailable("missing_dependency:psycopg") from exc
    from psycopg.rows import dict_row

    return psycopg.connect(
        url,
        connect_timeout=max(1, int(timeout_seconds)),
        row_factory=dict_row,
    )


def _split_statements(script: str) -> list[str]:
    statements: list[str] = []
    for raw in script.split(";"):
        statement = raw.strip()
        if not statement:
            continue
        statements.append(statement)
    return statements


class PostgresDatabase:
    """PostgreSQL implementation of the small ``DatabasePort`` used by V1 code.

    The application repositories intentionally speak a SQLite-shaped SQL. This
    adapter keeps that surface stable and translates placeholders and the few
    SQLite-specific statements at the persistence boundary.
    """

    def __init__(
        self,
        url: str,
        *,
        schema_path: Path | str | None = None,
        connect_timeout_seconds: int = 3,
        connect_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        if not (url or "").strip():
            raise PostgresUnavailable("missing_connection_url")
        self.url = url
        self.schema_path = Path(schema_path) if schema_path else None
        self.connect_timeout_seconds = max(1, int(connect_timeout_seconds or 1))
        self._connect_factory = connect_factory or _default_connect_factory
        self._local = threading.local()

    def _connect(self) -> Any:
        try:
            return self._connect_factory(self.url, self.connect_timeout_seconds)
        except PostgresUnavailable:
            raise
        except Exception as exc:  # pragma: no cover - depends on live database
            raise PostgresUnavailable("postgres_connection_failed") from exc

    @contextmanager
    def connection(self) -> Iterator[Any]:
        active = getattr(self._local, "transaction_connection", None)
        if active is not None:
            yield active
            return
        conn = self._connect()
        try:
            yield conn
            commit = getattr(conn, "commit", None)
            if callable(commit):
                commit()
        except BaseException:
            rollback = getattr(conn, "rollback", None)
            if callable(rollback):
                rollback()
            raise
        finally:
            close = getattr(conn, "close", None)
            if callable(close):
                close()

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        active = getattr(self._local, "transaction_connection", None)
        if active is not None:
            yield active
            return
        conn = self._connect()
        self._local.transaction_connection = conn
        try:
            yield conn
            commit = getattr(conn, "commit", None)
            if callable(commit):
                commit()
        except BaseException:
            rollback = getattr(conn, "rollback", None)
            if callable(rollback):
                rollback()
            raise
        finally:
            self._local.transaction_connection = None
            close = getattr(conn, "close", None)
            if callable(close):
                close()

    def init_schema(self) -> None:
        script = None
        if self.schema_path is not None:
            try:
                script = self.schema_path.read_text(encoding="utf-8")
            except OSError:
                script = None
        if not script:
            script = build_postgres_schema_sql()
        with self.connection() as conn:
            for statement in _split_statements(script):
                conn.execute(statement)

    def execute(
        self,
        sql: str,
        params: Sequence[Any] = (),
        *,
        conn: Any | None = None,
    ) -> int:
        translated = translate_sql(sql)
        if conn is not None:
            cursor = conn.execute(translated, tuple(params))
            return int(getattr(cursor, "rowcount", 0) or 0)
        with self.connection() as own:
            cursor = own.execute(translated, tuple(params))
            return int(getattr(cursor, "rowcount", 0) or 0)

    def execute_rowcount(
        self,
        sql: str,
        params: Sequence[Any] = (),
        *,
        conn: Any | None = None,
    ) -> int:
        translated = translate_sql(sql)
        if conn is not None:
            cursor = conn.execute(translated, tuple(params))
            return int(getattr(cursor, "rowcount", 0) or 0)
        with self.connection() as own:
            cursor = own.execute(translated, tuple(params))
            return int(getattr(cursor, "rowcount", 0) or 0)

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        translated = translate_sql(sql)
        with self.connection() as conn:
            for row in rows:
                conn.execute(translated, tuple(row))

    def fetchone(
        self, sql: str, params: Sequence[Any] = ()
    ) -> dict[str, Any] | None:
        translated = translate_sql(sql)
        with self.connection() as conn:
            row = conn.execute(translated, tuple(params)).fetchone()
        return dict(row) if row is not None else None

    def fetchall(
        self, sql: str, params: Sequence[Any] = ()
    ) -> list[dict[str, Any]]:
        pragma = re.match(
            r"\s*PRAGMA\s+table_info\(([A-Za-z0-9_]+)\)\s*$",
            sql,
            flags=re.IGNORECASE,
        )
        if pragma:
            rows = self._table_columns(pragma.group(1))
            return rows
        translated = translate_sql(sql)
        with self.connection() as conn:
            rows = conn.execute(translated, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def _table_columns(self, table: str) -> list[dict[str, Any]]:
        rows = self.fetchall(
            """
            SELECT column_name AS name
              FROM information_schema.columns
             WHERE table_schema = 'public' AND table_name = ?
             ORDER BY ordinal_position
            """,
            (table,),
        )
        return [
            {"cid": index, "name": row["name"], "pk": 0}
            for index, row in enumerate(rows)
        ]

    def table_names(self) -> set[str]:
        rows = self.fetchall(
            """
            SELECT table_name AS name
              FROM information_schema.tables
             WHERE table_schema = 'public'
            """
        )
        return {str(row["name"]) for row in rows}


__all__ = [
    "PostgresDatabase",
    "PostgresUnavailable",
    "build_postgres_schema_sql",
    "translate_sql",
]
