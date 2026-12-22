from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path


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
    assert result["sqlite_table_count"] == 54
    assert result["postgres_table_count"] == 55
    assert result["sqlite_index_count"] == 45
    assert result["postgres_index_count"] == 45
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
