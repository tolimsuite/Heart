"""Apply pending PostgreSQL migrations: python scripts/migrate_postgres.py --url ..."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.infrastructure.persistence.migrations import (  # noqa: E402
    apply_postgres_migrations,
    list_migration_files,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply memory-gateway PostgreSQL migrations")
    parser.add_argument(
        "--url",
        default=os.getenv("MEMORY_GATEWAY_DB_URL", ""),
        help="PostgreSQL DSN (default: MEMORY_GATEWAY_DB_URL; never printed)",
    )
    parser.add_argument(
        "--migrations-dir",
        default=None,
        help="migration directory (default: ./migrations)",
    )
    args = parser.parse_args(argv)
    if not str(args.url or "").strip():
        print(json.dumps({"ok": False, "error": "database_url_missing"}, ensure_ascii=False))
        return 2
    try:
        files = list_migration_files(args.migrations_dir)
        result = apply_postgres_migrations(args.url, args.migrations_dir)
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(
            json.dumps(
                {"ok": False, "error": str(exc), "error_type": type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 1
    except Exception as exc:  # never echo DSNs or driver detail
        print(
            json.dumps(
                {"ok": False, "error": "postgres_migration_failed", "error_type": type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "total": len(files),
                "applied": list(result.applied),
                "skipped": list(result.skipped),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

