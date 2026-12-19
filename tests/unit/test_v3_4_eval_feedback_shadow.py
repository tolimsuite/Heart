from __future__ import annotations

from pathlib import Path

import pytest

from app.capabilities.governance.eval.offline import (
    LocalOfflineRegressionEvaluator,
    OfflineEvaluatorRuntime,
    builtin_offline_cases,
)
from app.capabilities.governance.eval.shadow import ShadowEvalService
from app.core.config.settings import Settings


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


def test_v34_settings_defaults_and_env(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.offline_eval_backend == "mock"
    assert settings.offline_eval_dataset_path is None
    assert settings.threshold_calibration_enabled is False
    assert settings.shadow_eval_enabled is False
    assert settings.shadow_eval_sample_rate == 0.0
    assert settings.offline_eval_api_key is None
    monkeypatch.setenv("MEMORY_GATEWAY_OFFLINE_EVAL_BACKEND", "vlmeval")
    monkeypatch.setenv("MEMORY_GATEWAY_OFFLINE_EVAL_DATASET_PATH", "C:/tmp/cases.json")
    monkeypatch.setenv("MEMORY_GATEWAY_THRESHOLD_CALIBRATION_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_SHADOW_EVAL_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_SHADOW_EVAL_SAMPLE_RATE", "0.25")
    monkeypatch.setenv("OFFLINE_EVAL_API_KEY", "unit-offline-key")
    monkeypatch.setenv("OFFLINE_EVAL_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("OFFLINE_EVAL_MODEL", "unit-offline-model")
    from app.core.config.settings import get_settings

    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.offline_eval_backend == "vlmeval"
        assert parsed.offline_eval_dataset_path == "C:/tmp/cases.json"
        assert parsed.threshold_calibration_enabled is True
        assert parsed.shadow_eval_enabled is True
        assert parsed.shadow_eval_sample_rate == 0.25
        assert parsed.offline_eval_api_key == "unit-offline-key"
        assert parsed.offline_eval_base_url == "http://127.0.0.1:9"
        assert parsed.offline_eval_model == "unit-offline-model"
    finally:
        get_settings.cache_clear()


def test_local_offline_evaluator_builtin_metrics() -> None:
    result = LocalOfflineRegressionEvaluator().evaluate(
        builtin_offline_cases(), {"model_version": "m1"}
    )
    metrics = result["metrics"]
    assert metrics["case_count"] == 4
    assert metrics["pass_rate"] > 0
    assert metrics["fail_rate"] > 0
    assert metrics["suspect_rate"] > 0
    assert abs(
        metrics["pass_rate"] + metrics["suspect_rate"] + metrics["fail_rate"] - 1.0
    ) < 1e-6
    assert metrics["failure_modes_distribution"]
    assert metrics["cross_modal_consistency_avg"] > 0
    assert "dedup_hit_rate" in metrics
    assert "cost_placeholder" in metrics
    assert len(result["details"]) == 4
    assert result["degraded"] is False


def test_offline_backend_fallbacks_are_explicit(tmp_path: Path) -> None:
    vlmeval = OfflineEvaluatorRuntime(
        _settings(tmp_path, offline_eval_backend="vlmeval")
    )
    result = vlmeval.evaluate(builtin_offline_cases())
    assert result["degraded"] is True
    assert "missing_dependency:vlmeval" == result["degradation_reason"]
    assert result["backend"] == "mock"
    assert result["metrics"]["case_count"] == 4

    api = OfflineEvaluatorRuntime(
        _settings(tmp_path, offline_eval_backend="api")
    )
    result = api.evaluate(builtin_offline_cases())
    assert result["degraded"] is True
    assert result["degradation_reason"] == "missing_credentials:offline_eval"
    assert result["backend"] == "mock"


def test_shadow_sampling_disabled_zero_explicit_and_rate(tmp_path: Path) -> None:
    disabled = ShadowEvalService(None, _settings(tmp_path))
    assert disabled.should_evaluate(
        tenant_id="tenant_demo", user_id="user_demo", task_id="task_1",
        options={"shadow_eval": True},
    )[0] is False

    enabled_zero = ShadowEvalService(
        None,
        _settings(tmp_path, shadow_eval_enabled=True, shadow_eval_sample_rate=0.0),
    )
    assert enabled_zero.should_evaluate(
        tenant_id="tenant_demo", user_id="user_demo", task_id="task_1",
    )[0] is False
    accepted, reason, bucket = enabled_zero.should_evaluate(
        tenant_id="tenant_demo", user_id="user_demo", task_id="task_1",
        options={"shadow_eval": True},
    )
    assert accepted is True
    assert reason == "explicit"
    assert bucket is not None

    enabled_full = ShadowEvalService(
        None,
        _settings(tmp_path, shadow_eval_enabled=True, shadow_eval_sample_rate=1.0),
    )
    accepted, reason, _ = enabled_full.should_evaluate(
        tenant_id="tenant_demo", user_id="user_demo", task_id="task_1",
    )
    assert accepted is True
    assert reason == "sampled"
