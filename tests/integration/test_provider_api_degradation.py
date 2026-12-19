from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, *, fallback: bool) -> Settings:
    return Settings(
        base_dir=PROJECT_ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=PROJECT_ROOT / "configs" / "harness",
        provider="doubao",
        provider_fallback_to_mock=fallback,
    )


def test_unconfigured_provider_returns_explicit_config_error(tmp_path):
    app = create_app(_settings(tmp_path, fallback=False))
    client = TestClient(app)
    response = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": "契约回归：雨夜街头，5秒，16:9"},
    )
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "provider_config_error"
    assert body["error"]["details"]["failure_modes"] == ["provider_config_error"]
    client.close()


def test_configured_fallback_is_marked_degraded_not_plain_success(tmp_path):
    app = create_app(_settings(tmp_path, fallback=True))
    client = TestClient(app)
    response = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": "契约回归：雨夜街头，5秒，16:9"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded_with_suspect"
    assert body["result"]["provider_degraded"] is True
    assert body["provider_telemetry"]["degraded"] is True
    assert body["provider_input"]["raw_prompt_passthrough"] is False
    client.close()
