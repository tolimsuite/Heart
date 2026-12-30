from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

from app.infrastructure.persistence.postgres import build_postgres_schema_sql


ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "heart_check_schema_parity", ROOT / "scripts" / "check_schema_parity.py"
)
parity = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(parity)


def test_sqlite_and_postgres_migrations_have_parity() -> None:
    sqlite = parity.sqlite_schema()
    postgres = parity.postgres_schema(ROOT / "migrations")
    result = parity.compare_schemas(sqlite, postgres)
    assert result["ok"] is True, json.dumps(result, ensure_ascii=False)
    # 025/026 add the version log, state table, integer revision log and their
    # indexes; 027 adds the server-side OIDC logout session table and index;
    # 028 adds the back-channel logout revocation table and index.
    assert result["sqlite_table_count"] == 60
    assert result["postgres_table_count"] == 61
    assert result["sqlite_index_count"] == 50
    assert result["postgres_index_count"] == 50
    assert result["column_differences"] == []
    assert result["index_differences"] == []
    assert {item["name"] for item in result["allowed_dialect_differences"]} == {
        "schema_migration",
        "vector_index.embedding",
    }
    # A column starting with CHECK must not be mistaken for a table constraint.
    assert "checks_json" in postgres["tables"]["prompt_enhancement_run"]
    for index in (
        "idx_harness_profile_product_status",
        "idx_memory_item_temporal",
        "idx_policy_version_lookup",
        "idx_storage_archive_tenant",
        "idx_kg_entity_tenant",
        "idx_kg_relation_tenant",
    ):
        assert index in sqlite["indexes"]
        assert sqlite["indexes"][index] == postgres["indexes"][index]


def test_schema_parity_checker_reports_unexpected_drift() -> None:
    sqlite = parity.sqlite_schema()
    postgres = parity.postgres_schema(ROOT / "migrations")
    drifted = copy.deepcopy(postgres)
    drifted["tables"]["prompt_enhancement_run"].remove("checks_json")
    drifted["tables"].pop("scheduled_job")
    drifted["indexes"].pop("idx_scheduled_job_due")
    result = parity.compare_schemas(sqlite, drifted)
    assert result["ok"] is False
    assert "scheduled_job" in result["missing_tables_in_postgres"]
    assert any(
        item["table"] == "prompt_enhancement_run"
        and "checks_json" in item["missing_in_postgres"]
        for item in result["column_differences"]
    )
    assert any(
        item["index"] == "idx_scheduled_job_due" for item in result["index_differences"]
    )


def test_schema_parity_cli_returns_zero_for_current_tree(capsys) -> None:
    assert parity.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["allowed_dialect_differences"]


def test_model_registry_override_payload_is_jsonb_only() -> None:
    sql = build_postgres_schema_sql()
    assert sql.count("payload_json JSONB NOT NULL") == 1
    assert "CREATE TABLE IF NOT EXISTS model_registry_override" in sql
    migration = (
        ROOT / "migrations" / "024_model_registry_admin.sql"
    ).read_text(encoding="utf-8")
    assert "payload_json JSONB NOT NULL" in migration
    assert migration.count("payload_json JSONB NOT NULL") == 1


def test_model_registry_change_revision_is_autoincrement_in_both_dialects() -> None:
    sql = build_postgres_schema_sql()
    assert "CREATE TABLE IF NOT EXISTS model_registry_change" in sql
    assert "revision BIGSERIAL PRIMARY KEY" in sql
    migration = (
        ROOT / "migrations" / "026_model_registry_change.sql"
    ).read_text(encoding="utf-8")
    assert "revision BIGSERIAL PRIMARY KEY" in migration
