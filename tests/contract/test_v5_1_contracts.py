from __future__ import annotations

import inspect
import re
from pathlib import Path

from app.core.contracts import GenerationTaskRequest
from app.capabilities.governance.events.canvas import _SOURCE_EVENTS, _TASK_STATUS
from app.capabilities.memory.memory.service import MemoryWriteEvaluation, MemoryWriteResult
from app.capabilities.media.quality.gate import QualityGate, QualityResult
from app.capabilities.governance.security.rbac import required_permission, role_has_permission
from app.core.config.settings import Settings
from app.domain.models.events import EVENT_TYPES
from app.domain.models.provider import ProviderRequest
from app.core.main import create_app

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "v5_1_contract.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path).rstrip(".,)")


def test_v5_1_contracts_are_registered_in_docs_and_openapi(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    paths = app.openapi().get("paths", {})
    assert "/api/v1/tasks/{task_id}/cancel" in paths
    assert "post" in paths["/api/v1/tasks/{task_id}/cancel"]
    assert "/api/v1/generation/tasks" in paths

    docs_text = " ".join(
        path.read_text(encoding="utf-8")
        for path in list((ROOT / "docs").glob("*.md")) + [ROOT / "README.md"]
    )
    documented = {
        _shape(token)
        for token in re.findall(r"/api/v1/[A-Za-z0-9_/{}.\\-]+", docs_text)
    }
    assert _shape("/api/v1/tasks/{task_id}/cancel") in documented
    assert _shape("/api/v1/generation/tasks") in documented

    contracts = (ROOT / "docs" / "v1-contracts.md").read_text(encoding="utf-8")
    for token in (
        "Idempotency-Key",
        "Idempotency-Replayed",
        "idempotency_conflict",
        "idempotency_in_progress",
        "task_not_cancelable",
        "task_cancel_unsupported",
        "task:cancel",
        "task.canceled",
        "idempotency_record",
        "MEMORY_GATEWAY_IDEMPOTENCY_ENABLED",
        "MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS",
        "011_v5_1_task_idempotency.sql",
    ):
        assert token in contracts, token
    assert "V5-1" in (ROOT / "docs" / "architecture-overview.md").read_text(encoding="utf-8")
    assert "V5-1" in (ROOT / "docs" / "gateway-guide.md").read_text(encoding="utf-8")


def test_v5_1_env_and_migration_docs_are_synced() -> None:
    env_text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "MEMORY_GATEWAY_IDEMPOTENCY_ENABLED=true" in env_text
    assert "MEMORY_GATEWAY_IDEMPOTENCY_TTL_HOURS=24" in env_text
    migration = (ROOT / "migrations" / "011_v5_1_task_idempotency.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS idempotency_record" in migration
    assert "CREATE INDEX IF NOT EXISTS idx_idempotency_record_expires_at" in migration
    assert "DROP TABLE IF EXISTS idempotency_record" in migration
    readme = (ROOT / "migrations" / "README.md").read_text(encoding="utf-8")
    assert "011_v5_1_task_idempotency.sql" in readme
    assert "idempotency_record" in readme


def test_v5_1_does_not_change_frozen_provider_and_quality_contracts() -> None:
    fields = set(ProviderRequest.model_fields)
    assert fields == {"task_id", "trace_id", "provider", "model", "prompt", "params", "metadata"}
    assert "raw_prompt" not in fields
    assert ProviderRequest.model_config.get("extra") == "forbid"

    required_quality = {
        "quality_score", "overall_score", "modality_scores", "cross_modal_scores",
        "failure_modes", "decision", "retry_action", "human_review_required", "details",
    }
    assert required_quality.issubset(set(QualityResult.model_fields))
    gate_methods = {name for name, _ in inspect.getmembers(QualityGate, callable)}
    assert {"evaluate", "precheck", "evaluate_decomposition", "persist"}.issubset(gate_methods)

    required_evaluation = {
        "worth_remembering", "memory_type", "scope", "importance", "confidence",
        "ttl_at", "source_type", "pollution_risk", "decision",
    }
    assert required_evaluation.issubset(set(MemoryWriteEvaluation.model_fields))
    assert {"written", "memory", "evaluation", "dedup", "candidate"}.issubset(
        set(MemoryWriteResult.model_fields)
    )

    generation_fields = set(GenerationTaskRequest.model_fields)
    assert {"raw_prompt", "tenant_id", "user_id", "project_id", "canvas_id"}.issubset(generation_fields)
    assert "idempotency_key" not in generation_fields  # V5-1 uses the HTTP header, not a body field


def test_dedup_relation_existing_required_columns_unchanged(client) -> None:
    columns = {
        row["name"] for row in client.app.state.container.db.fetchall("PRAGMA table_info(dedup_relation)")
    }
    assert {
        "tenant_id", "level", "dedup_level", "similarity", "time_offset_ms",
        "source_segment_range", "target_segment_range", "decision", "reviewed_decision",
    }.issubset(columns)


def test_v5_1_events_canvas_and_permission_contract() -> None:
    assert EVENT_TYPES.count("task.canceled") == 1
    assert "task.canceled" in _SOURCE_EVENTS
    assert _TASK_STATUS["task.canceled"] == "canceled"
    assert required_permission("POST", "/api/v1/tasks/task_1/cancel") == "task:cancel"
    assert required_permission("POST", "/api/v1/generation/tasks") == "generation:submit"
    assert role_has_permission("editor", "task:cancel")
    assert not role_has_permission("viewer", "task:cancel")
    assert not role_has_permission("auditor", "task:cancel")


def test_v5_1_idempotency_record_columns_on_fresh_local_app(client) -> None:
    columns = {
        row["name"]: row
        for row in client.app.state.container.db.fetchall("PRAGMA table_info(idempotency_record)")
    }
    assert set(columns) == {
        "tenant_id", "operation", "idempotency_key", "request_fingerprint", "status",
        "response_json", "task_id", "created_at", "completed_at", "expires_at",
    }
    assert columns["status"]["dflt_value"] == "'in_progress'"
    assert columns["response_json"]["notnull"] == 0
    assert columns["task_id"]["notnull"] == 0
    assert columns["completed_at"]["notnull"] == 0
    indexes = client.app.state.container.db.fetchall("PRAGMA index_list(idempotency_record)")
    assert indexes
    assert any("expires_at" in str(row) for row in client.app.state.container.db.fetchall("PRAGMA index_info(idx_idempotency_record_expires_at)"))
