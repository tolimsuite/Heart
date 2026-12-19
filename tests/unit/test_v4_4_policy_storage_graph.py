from __future__ import annotations

from pathlib import Path

from app.capabilities.memory.knowledge_graph.service import KnowledgeGraphService
from app.capabilities.governance.policy.engine import PolicyEngine
from app.capabilities.governance.storage.tiering import StorageTieringService
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_v44_settings_defaults_and_env(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.policy_engine_enabled is True
    assert settings.policy_dir == "configs/policies"
    assert settings.policy_dry_run is False
    assert settings.storage_tiering_enabled is False
    assert settings.storage_cold_after_days == 30
    assert settings.storage_archive_prefix is None
    assert settings.multimodal_enabled is False
    assert settings.knowledge_graph_enabled is False
    assert settings.knowledge_graph_backend == "local"
    monkeypatch.setenv("MEMORY_GATEWAY_POLICY_ENGINE_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_POLICY_DIR", "C:/tmp/policies")
    monkeypatch.setenv("MEMORY_GATEWAY_POLICY_DRY_RUN", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_STORAGE_TIERING_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_STORAGE_COLD_AFTER_DAYS", "9")
    monkeypatch.setenv("MEMORY_GATEWAY_STORAGE_ARCHIVE_PREFIX", "s3://archive")
    monkeypatch.setenv("MEMORY_GATEWAY_MULTIMODAL_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_KNOWLEDGE_GRAPH_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_KNOWLEDGE_GRAPH_BACKEND", "neo4j")
    monkeypatch.setenv("NEO4J_URL", "bolt://127.0.0.1:7687")
    monkeypatch.setenv("NEO4J_USER", "neo4j")
    monkeypatch.setenv("NEO4J_PASSWORD", "unit-password")
    from app.core.config.settings import get_settings

    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.policy_engine_enabled is False
        assert parsed.policy_dir == "C:/tmp/policies"
        assert parsed.policy_dry_run is True
        assert parsed.storage_tiering_enabled is True
        assert parsed.storage_cold_after_days == 9
        assert parsed.storage_archive_prefix == "s3://archive"
        assert parsed.multimodal_enabled is True
        assert parsed.knowledge_graph_enabled is True
        assert parsed.knowledge_graph_backend == "neo4j"
        assert parsed.neo4j_url == "bolt://127.0.0.1:7687"
        assert parsed.neo4j_user == "neo4j"
        assert parsed.neo4j_password == "unit-password"
    finally:
        get_settings.cache_clear()


def test_policy_engine_files_validation_dry_run_activation_rollback_and_corrupt(tmp_path: Path) -> None:
    db = Database(tmp_path / "policy.sqlite")
    db.init_schema()
    settings = _settings(tmp_path)
    engine = PolicyEngine(db, settings)
    assert engine.degraded is False
    assert sorted(engine.file_policies) == ["dedup", "memory", "quality", "quota", "safety"]
    current = engine.get_policy("dedup", "tenant_demo")
    assert current["config"]["semantic_duplicate_threshold"] == 0.92
    valid = engine.validate_policy("dedup", {"semantic_duplicate_threshold": 0.95, "semantic_suspect_threshold": 0.8})
    assert valid["valid"] is True
    invalid = engine.validate_policy("dedup", {"semantic_duplicate_threshold": 1.5, "semantic_suspect_threshold": 0.8})
    assert invalid["valid"] is False
    dry = engine.dry_run("dedup", "tenant_demo", config={"semantic_duplicate_threshold": 0.95, "semantic_suspect_threshold": 0.8}, version="2.0.0")
    assert dry["dry_run"] is True
    assert dry["applied"] is False
    assert dry["would_change"] is True
    assert "semantic_duplicate_threshold" in dry["changed_fields"]
    assert engine.get_policy("dedup", "tenant_demo")["version"] == "1.0.0"

    activated = engine.activate("dedup", "tenant_demo", version="2.0.0", config={"semantic_duplicate_threshold": 0.95, "semantic_suspect_threshold": 0.8}, actor="unit")
    assert activated["activated"] is True
    assert activated["version"] == "2.0.0"
    assert activated["config"]["semantic_duplicate_threshold"] == 0.95
    # tenant override doesn't leak to another tenant
    assert engine.get_policy("dedup", "tenant_other")["config"]["semantic_duplicate_threshold"] == 0.92
    rolled = engine.rollback("dedup", "tenant_demo", version="1.0.0", actor="unit")
    assert rolled["action"] == "rollback"
    assert rolled["version"] == "1.0.0"
    assert rolled["config"]["semantic_duplicate_threshold"] == 0.92

    # corrupt policy directory falls back to builtin defaults, explicitly degraded
    bad_dir = tmp_path / "bad-policies"
    bad_dir.mkdir()
    (bad_dir / "quality.json").write_text("{not-json", encoding="utf-8")
    (bad_dir / "dedup.json").write_text(
        '{"name":"dedup","version":"bad","config":{"semantic_duplicate_threshold":9}}',
        encoding="utf-8",
    )
    bad_engine = PolicyEngine(db, _settings(tmp_path, policy_dir=str(bad_dir)))
    assert bad_engine.degraded is True
    assert any("policy_load_failed" in item for item in bad_engine.degradation_reasons)
    assert any("policy_invalid" in item for item in bad_engine.degradation_reasons)
    assert bad_engine.get_policy("dedup", "tenant_demo")["config"]["semantic_duplicate_threshold"] == 0.92


def test_storage_tiering_and_kg_disabled_defaults(tmp_path: Path) -> None:
    db = Database(tmp_path / "default.sqlite")
    db.init_schema()
    settings = _settings(tmp_path)
    tiering = StorageTieringService(db, settings)
    result = tiering.run(tenant_id="tenant_demo", dry_run=True)
    assert result["enabled"] is False
    assert result["executed"] is False
    kg = KnowledgeGraphService(db, settings)
    assert kg.enabled is False
    assert kg.info()["effective"] == "disabled"
    created = kg.upsert_entity(tenant_id="tenant_demo", name="X")
    assert created["enabled"] is False
    assert kg.search("tenant_demo", query="X")["count"] == 0

    degraded_kg = KnowledgeGraphService(
        db, _settings(tmp_path, knowledge_graph_enabled=True, knowledge_graph_backend="graphiti")
    )
    assert degraded_kg.enabled is True
    assert degraded_kg.degraded is True
    assert degraded_kg.degradation_reason == "missing_config:graphiti"
    assert degraded_kg.info()["effective"] == "local"
