from __future__ import annotations

"""Static parity check: SQLite auto-schema versus PostgreSQL migrations.

The checker parses additive PostgreSQL migrations without connecting to a live
PostgreSQL server. It compares final table names, column names, and explicit
index names/columns. Type spellings differ between the two dialects and are
intentionally not compared.
"""

import argparse
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]

# Documented dialect-specific objects that are not schema drift.
ALLOWED_POSTGRES_ONLY_TABLES = {
    "schema_migration": "PostgreSQL migration-runner ledger consumed only by scripts/migrate_postgres.py",
}
ALLOWED_POSTGRES_ONLY_COLUMNS = {
    ("vector_index", "embedding"): "optional pgvector embedding column added by migration 002; SQLite uses vector_json",
}


def _strip_comments(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _statements(sql: str) -> list[str]:
    return [part.strip() for part in sql.split(";") if part.strip()]


def _identifier(value: str) -> str:
    return value.strip().strip('"').strip("`").casefold()


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    quote: str | None = None
    for index, char in enumerate(body):
        if quote:
            if char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:index].strip())
            start = index + 1
    tail = body[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _column_items(body: str) -> list[str]:
    columns: list[str] = []
    constraint_pattern = re.compile(
        r"^(?:CONSTRAINT\b|PRIMARY\s+KEY\b|UNIQUE\s*\(|FOREIGN\s+KEY\b|CHECK\s*\(|EXCLUDE\b)",
        re.I,
    )
    for item in _split_top_level(body):
        if constraint_pattern.match(item):
            continue
        match = re.match(r"([\w\"]+)\s+(.+)", item, re.S)
        if match:
            columns.append(_identifier(match.group(1)))
    return columns


def postgres_schema(migrations_dir: Path) -> dict[str, Any]:
    tables: dict[str, list[str]] = {}
    indexes: dict[str, dict[str, Any]] = {}
    for path in sorted(migrations_dir.glob("*.sql")):
        text = _strip_comments(path.read_text(encoding="utf-8"))
        for raw in _statements(text):
            sql = " ".join(raw.split())
            create = re.match(
                r"CREATE TABLE(?: IF NOT EXISTS)?\s+([\w\"]+)\s*\((.*)\)$",
                sql,
                re.I | re.S,
            )
            if create:
                name = _identifier(create.group(1))
                tables[name] = _column_items(create.group(2))
                continue
            alter = re.match(
                r"ALTER TABLE(?: IF EXISTS)?\s+(?:ONLY\s+)?([\w\"]+)\s+(.*)$",
                sql,
                re.I | re.S,
            )
            if alter:
                table = _identifier(alter.group(1))
                action = alter.group(2)
                add = re.match(
                    r"ADD(?:\s+COLUMN)?(?: IF NOT EXISTS)?\s+([\w\"]+)\s+",
                    action,
                    re.I,
                )
                if add and table in tables:
                    column = _identifier(add.group(1))
                    if column not in tables[table]:
                        tables[table].append(column)
                continue
            drop_table = re.match(
                r"DROP TABLE(?: IF EXISTS)?\s+([\w\"]+)", sql, re.I
            )
            if drop_table:
                name = _identifier(drop_table.group(1))
                tables.pop(name, None)
                indexes = {
                    key: meta for key, meta in indexes.items() if meta["table"] != name
                }
                continue
            create_index = re.match(
                r"CREATE\s+(UNIQUE\s+)?INDEX(?: IF NOT EXISTS)?\s+([\w\"]+)\s+ON\s+(?:ONLY\s+)?([\w\"]+)\s*\(([^)]*)\)",
                sql,
                re.I,
            )
            if create_index:
                indexes[_identifier(create_index.group(2))] = {
                    "table": _identifier(create_index.group(3)),
                    "columns": [
                        _identifier(item.split("(")[0].split()[0])
                        for item in create_index.group(4).split(",")
                        if item.strip()
                    ],
                    "unique": bool(create_index.group(1)),
                }
                continue
            drop_index = re.match(
                r"DROP INDEX(?: IF EXISTS)?\s+([\w\"]+)", sql, re.I
            )
            if drop_index:
                indexes.pop(_identifier(drop_index.group(1)), None)
    return {"tables": tables, "indexes": indexes}


def sqlite_schema(database_path: Path | None = None) -> dict[str, Any]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.infrastructure.persistence.database import Database

    cleanup = None
    if database_path is None:
        cleanup = tempfile.TemporaryDirectory()
        database_path = Path(cleanup.name) / "schema.sqlite"
    try:
        db = Database(Path(database_path))
        db.init_schema()
        connection = sqlite3.connect(str(database_path))
        try:
            tables: dict[str, list[str]] = {}
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for (name,) in rows:
                tables[name.casefold()] = [
                    str(item[1]).casefold()
                    for item in connection.execute(
                        "PRAGMA table_info(" + chr(34) + str(name).replace(chr(34), chr(34) * 2) + chr(34) + ")"
                    ).fetchall()
                ]
            indexes: dict[str, dict[str, Any]] = {}
            rows = connection.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
            ).fetchall()
            for name, table, sql in rows:
                unique = bool(re.search(r"CREATE\s+UNIQUE\s+INDEX", str(sql or ""), re.I))
                columns = [
                    str(item[2]).casefold()
                    for item in connection.execute(
                        "PRAGMA index_info(" + chr(34) + str(name).replace(chr(34), chr(34) * 2) + chr(34) + ")"
                    ).fetchall()
                    if item[2] is not None
                ]
                indexes[name.casefold()] = {
                    "table": str(table).casefold(),
                    "columns": columns,
                    "unique": unique,
                }
            return {"tables": tables, "indexes": indexes}
        finally:
            connection.close()
    finally:
        if cleanup is not None:
            cleanup.cleanup()


def compare_schemas(
    sqlite: dict[str, Any], postgres: dict[str, Any]
) -> dict[str, Any]:
    sqlite_tables = sqlite["tables"]
    postgres_tables = postgres["tables"]
    table_names = sorted(set(sqlite_tables) | set(postgres_tables))
    column_differences: list[dict[str, Any]] = []
    for table in table_names:
        if table not in sqlite_tables or table not in postgres_tables:
            continue
        sqlite_columns = set(sqlite_tables[table])
        postgres_columns = set(postgres_tables[table])
        missing_in_postgres = sorted(sqlite_columns - postgres_columns)
        missing_in_sqlite = sorted(postgres_columns - sqlite_columns)
        if missing_in_postgres or missing_in_sqlite:
            column_differences.append(
                {
                    "table": table,
                    "missing_in_postgres": missing_in_postgres,
                    "missing_in_sqlite": missing_in_sqlite,
                }
            )
    sqlite_indexes = sqlite["indexes"]
    postgres_indexes = postgres["indexes"]
    index_differences: list[dict[str, Any]] = []
    for name in sorted(set(sqlite_indexes) | set(postgres_indexes)):
        left = sqlite_indexes.get(name)
        right = postgres_indexes.get(name)
        if left is None or right is None:
            index_differences.append(
                {
                    "index": name,
                    "missing_in_postgres": name if left is not None else None,
                    "missing_in_sqlite": name if right is not None else None,
                }
            )
            continue
        if (
            left["table"] != right["table"]
            or left["columns"] != right["columns"]
            or left["unique"] != right["unique"]
        ):
            index_differences.append(
                {"index": name, "sqlite": left, "postgres": right}
            )
    allowed_dialect_differences: list[dict[str, str]] = []
    missing_tables_in_postgres = sorted(set(sqlite_tables) - set(postgres_tables))
    missing_tables_in_sqlite = []
    for table in sorted(set(postgres_tables) - set(sqlite_tables)):
        reason = ALLOWED_POSTGRES_ONLY_TABLES.get(table)
        if reason:
            allowed_dialect_differences.append(
                {"kind": "table", "name": table, "reason": reason}
            )
        else:
            missing_tables_in_sqlite.append(table)
    filtered_column_differences: list[dict[str, Any]] = []
    for difference in column_differences:
        table = difference["table"]
        remaining = []
        for column in difference["missing_in_sqlite"]:
            reason = ALLOWED_POSTGRES_ONLY_COLUMNS.get((table, column))
            if reason:
                allowed_dialect_differences.append(
                    {
                        "kind": "column",
                        "name": table + "." + column,
                        "reason": reason,
                    }
                )
            else:
                remaining.append(column)
        if difference["missing_in_postgres"] or remaining:
            filtered_column_differences.append(
                {
                    "table": table,
                    "missing_in_postgres": difference["missing_in_postgres"],
                    "missing_in_sqlite": remaining,
                }
            )
    return {
        "ok": not (
            missing_tables_in_postgres
            or missing_tables_in_sqlite
            or filtered_column_differences
            or index_differences
        ),
        "sqlite_table_count": len(sqlite_tables),
        "postgres_table_count": len(postgres_tables),
        "sqlite_index_count": len(sqlite_indexes),
        "postgres_index_count": len(postgres_indexes),
        "missing_tables_in_postgres": missing_tables_in_postgres,
        "missing_tables_in_sqlite": missing_tables_in_sqlite,
        "column_differences": filtered_column_differences,
        "index_differences": index_differences,
        "allowed_dialect_differences": allowed_dialect_differences,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrations", type=Path, default=ROOT / "migrations")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = compare_schemas(sqlite_schema(), postgres_schema(args.migrations))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        status = "OK" if result["ok"] else "DRIFT"
        print(
            f"schema parity: {status}; sqlite tables={result['sqlite_table_count']} "
            f"postgres tables={result['postgres_table_count']}; "
            f"sqlite indexes={result['sqlite_index_count']} postgres indexes={result['postgres_index_count']}"
        )
        for key in (
            "missing_tables_in_postgres",
            "missing_tables_in_sqlite",
            "column_differences",
            "index_differences",
        ):
            if result[key]:
                print(key + ": " + json.dumps(result[key], ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
