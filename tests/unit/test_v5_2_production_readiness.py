from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from app.core.config.preflight import (
    evaluate_production_preflight,
    evaluate_production_readiness,
    is_production_profile,
)
from app.core.config.settings import Settings
from app.infrastructure.persistence.migrations import (
    apply_postgres_migrations,
    list_migration_files,
)
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _secure_production_settings(tmp_path: Path, **overrides) -> Settings:
    settings = _settings(
        tmp_path,
        profile="production",
        db_url="postgresql://postgres@db.example/memory_gateway",
        vector_backend="pgvector",
        auth_enabled=True,
        brainid_oidc_issuer="https://brainid.example/oidc",
        brainid_oidc_client_id="heart-admin",
        brainid_oidc_client_secret="unit-test-oidc-secret",
        admin_session_secret="unit-test-admin-session-secret",
        rate_limit_enabled=True,
        kms_backend="env",
        kms_strict_mode=True,
        url_fetch_allow_localhost=False,
    )
    return replace(settings, **overrides) if overrides else settings


def test_production_profile_rejects_default_local_baseline_before_container(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), profile="production")
    report = evaluate_production_preflight(settings)
    codes = {finding.code for finding in report.errors}

    assert not report.ok
    assert {
        "profile_not_production",
        "auth_disabled",
        "rate_limit_disabled",
        "kms_strict_disabled",
        "kms_backend_local",
        "database_not_postgresql",
        "vector_backend_not_production",
        "url_fetch_localhost_allowed",
    } - {"profile_not_production"} <= codes
    with pytest.raises(RuntimeError, match="production preflight failed"):
        create_app(settings)
    assert not (tmp_path / "data").exists()


def test_secure_production_settings_pass_with_only_warnings(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    report = evaluate_production_preflight(_secure_production_settings(tmp_path))
    assert report.ok, report.as_dict()
    assert report.errors == ()
    warning_codes = {finding.code for finding in report.warnings}
    assert {
        "mock_provider",
        "mock_media",
        "rule_quality",
        "synchronous_task_engine",
        "local_object_store",
        "redis_url_missing",
    } <= warning_codes




def test_production_readiness_promotes_runtime_warnings_to_errors(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    baseline = evaluate_production_preflight(_secure_production_settings(tmp_path))
    assert baseline.ok
    readiness = evaluate_production_readiness(_secure_production_settings(tmp_path))
    assert not readiness.ok
    codes = {finding.code for finding in readiness.errors}
    assert {
        "readiness_mock_provider",
        "readiness_mock_media",
        "readiness_rule_quality",
        "readiness_synchronous_task_engine",
        "readiness_local_object_store",
        "readiness_redis_url_missing",
    } <= codes

    with pytest.raises(RuntimeError, match="production readiness failed"):
        create_app(
            _secure_production_settings(
                tmp_path / "strict",
                production_readiness_strict=True,
            )
        )
    assert not (tmp_path / "strict" / "data").exists()


def test_production_readiness_passes_when_real_runtime_backends_are_selected(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    settings = _secure_production_settings(
        tmp_path,
        provider="doubao",
        callback_signing_secret="unit-callback-secret",
        preprocess_backend="pyav",
        scene_backend="pyav",
        keyframe_backend="heuristic",
        ocr_backend="openai_compatible",
        asr_backend="openai_compatible",
        caption_backend="openai_compatible",
        summary_backend="openai_compatible",
        embedding_backend="doubao",
        video_fingerprinter="provena_audit",
        quality_backend="ayase",
        quality_judge="llm",
        task_engine="durable",
        object_store="s3",
        s3_bucket="unit-bucket",
        s3_access_key="unit-access",
        s3_secret_key="unit-secret",
        redis_url="redis://127.0.0.1:6379/0",
    )
    report = evaluate_production_readiness(settings)
    assert report.ok, report.as_dict()
    assert report.errors == ()


def test_default_production_quality_backend_is_builtin_and_not_degraded(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert 'MEMORY_GATEWAY_QUALITY_BACKEND: "${MEMORY_GATEWAY_QUALITY_BACKEND:-ayase_builtin}"' in compose
    env_example = (ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")
    assert "MEMORY_GATEWAY_QUALITY_BACKEND=ayase_builtin" in env_example

    settings = _secure_production_settings(
        tmp_path,
        provider="doubao",
        callback_signing_secret="unit-callback-secret",
        preprocess_backend="pyav",
        scene_backend="pyav",
        keyframe_backend="heuristic",
        ocr_backend="openai_compatible",
        asr_backend="openai_compatible",
        caption_backend="openai_compatible",
        summary_backend="openai_compatible",
        embedding_backend="doubao",
        video_fingerprinter="provena_audit",
        quality_backend="ayase_builtin",
        quality_judge="llm",
        vlm_judge="vlm",
        task_engine="durable",
        object_store="s3",
        s3_bucket="unit-bucket",
        s3_access_key="unit-access",
        s3_secret_key="unit-secret",
        redis_url="redis://127.0.0.1:6379/0",
    )
    report = evaluate_production_readiness(settings)
    assert report.ok, report.as_dict()
    assert report.errors == ()
    assert "rule_quality" not in {finding.code for finding in report.warnings}

    from app.infrastructure.quality.ayase_adapter import AyaseMetricsAdapter

    adapter = AyaseMetricsAdapter("ayase_builtin")
    assert adapter.effective_backend == "ayase_builtin"
    assert adapter.degraded is False
    assert adapter.degradation_reason is None


def test_readiness_rejects_legacy_media_backend_field_without_real_nodes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    settings = _secure_production_settings(
        tmp_path,
        provider="doubao",
        callback_signing_secret="unit-callback-secret",
        media_backend="doubao",
        quality_backend="ayase",
        quality_judge="llm",
        task_engine="durable",
        object_store="s3",
        s3_bucket="unit-bucket",
        s3_access_key="unit-access",
        s3_secret_key="unit-secret",
        redis_url="redis://127.0.0.1:6379/0",
    )
    report = evaluate_production_readiness(settings)
    assert not report.ok
    by_code = {finding.code: finding.message for finding in report.errors}
    assert "readiness_mock_media" in by_code
    for node in ("ocr_backend", "asr_backend", "embedding_backend", "video_fingerprinter"):
        assert node in by_code["readiness_mock_media"]


def test_production_readiness_strict_is_the_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    monkeypatch.delenv("MEMORY_GATEWAY_PRODUCTION_READINESS_STRICT", raising=False)
    settings = _secure_production_settings(tmp_path)
    assert settings.production_readiness_strict is True
    with pytest.raises(RuntimeError, match="production readiness failed"):
        create_app(settings)


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("auth_enabled", "auth_disabled"),
        ("rate_limit_enabled", "rate_limit_disabled"),
        ("kms_strict_mode", "kms_strict_disabled"),
        ("url_fetch_guard_enabled", "url_fetch_guard_disabled"),
        ("compliance_enabled", "compliance_disabled"),
        ("prompt_injection_guard_enabled", "prompt_injection_guard_disabled"),
        ("memory_poisoning_guard_enabled", "memory_poisoning_guard_disabled"),
    ],
)
def test_each_security_baseline_switch_blocks_production(monkeypatch, tmp_path: Path, field: str, code: str) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-test-pepper-value")
    settings = _secure_production_settings(tmp_path, **{field: False})
    codes = {finding.code for finding in evaluate_production_preflight(settings).errors}
    assert code in codes


def test_url_localhost_and_kms_requirements_are_blocking(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MEMORY_GATEWAY_API_KEY_PEPPER", raising=False)
    monkeypatch.delenv("API_KEY_PEPPER", raising=False)
    env_base = _secure_production_settings(
        tmp_path,
        url_fetch_allow_localhost=True,
        kms_backend="env",
    )
    codes = {finding.code for finding in evaluate_production_preflight(env_base).errors}
    assert {"url_fetch_localhost_allowed", "kms_pepper_missing"} <= codes

    vault_base = _secure_production_settings(tmp_path, kms_backend="vault")
    codes = {finding.code for finding in evaluate_production_preflight(vault_base).errors}
    assert "kms_vault_config_missing" in codes

    local_kms = _secure_production_settings(tmp_path, kms_backend="local")
    codes = {finding.code for finding in evaluate_production_preflight(local_kms).errors}
    assert "kms_backend_local" in codes


def test_preflight_report_never_echoes_connection_or_secret_values(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEMORY_GATEWAY_API_KEY_PEPPER", "unit-secret-pepper-value")
    secret_dsn = "postgresql://secret-user:unit-db-pass-123@secret-host.example/mg"
    settings = _secure_production_settings(
        tmp_path,
        db_url=secret_dsn,
        kms_vault_url="https://vault.invalid/secret-url",
        kms_vault_token="unit-vault-token-value",
        kms_backend="vault",
    )
    text = json.dumps(evaluate_production_preflight(settings).as_dict(), ensure_ascii=False)
    assert "unit-secret-pepper-value" not in text
    assert "fake-db-pass-123" not in text
    assert "unit-vault-token-value" not in text
    assert "secret-host" not in text
    assert "secret-url" not in text


def test_local_profile_does_not_execute_production_preflight(monkeypatch, tmp_path: Path) -> None:
    def unexpected_preflight(_settings):
        raise AssertionError("production preflight must not run for local profile")

    monkeypatch.setattr("app.core.main.evaluate_production_preflight", unexpected_preflight)
    settings = _settings(tmp_path)
    assert not is_production_profile(settings.profile)
    app = create_app(settings)
    assert app.title == "Memory-Enhanced AI Orchestration Gateway"


def test_production_preflight_cli_outputs_json_and_nonzero_on_errors() -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("MEMORY_GATEWAY_")
        and key not in {"API_KEY_PEPPER"}
    }
    env["MEMORY_GATEWAY_PROFILE"] = "production"
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "production_preflight.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(ROOT),
        timeout=60,
    )
    body = json.loads(completed.stdout)
    assert completed.returncode == 1
    assert body["ok"] is False
    assert body["profile"] == "production"
    assert any(item["code"] == "auth_disabled" for item in body["errors"])


def test_every_numbered_migration_records_its_version() -> None:
    files = list_migration_files()
    numbers = [path.name[:3] for path in files]
    assert numbers == [f"{index:03d}" for index in range(1, len(files) + 1)]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "schema_migration" in text
        assert f"'{path.stem}'" in text


def test_migration_runner_inputs_fail_fast_without_connecting(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="database_url is required"):
        apply_postgres_migrations("")
    with pytest.raises(FileNotFoundError):
        list_migration_files(tmp_path / "missing-migrations")
