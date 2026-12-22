from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.models.model_registry import ModelCapabilities, ModelEntry


ROOT = Path(__file__).resolve().parents[2]
SERVICE_TOKEN = "heart-right-hand-gateway-test-token"


def _settings(base: Path, **overrides) -> Settings:
    data = base / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "gateway.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        service_token=SERVICE_TOKEN,
        auth_enabled=True,
    )
    values.update(overrides)
    return Settings(**values)


def _add_mock_route(app) -> str:
    container = app.state.container
    route_key = "test:right-hand-text"
    container.model_registry.models.append(
        ModelEntry(
            provider="mock",
            model_name="right-hand-mock-text",
            route_key=route_key,
            capabilities=ModelCapabilities(
                max_duration_ms=10_000,
                min_duration_ms=1_000,
                resolutions=["720p"],
                aspect_ratios=["16:9", "9:16"],
                supports_audio=True,
                supports_reference_image=True,
                supports_first_last_frame=True,
            ),
            price={"per_second": 0.01},
            rate_limit={"requests_per_minute": 60, "concurrent_jobs": 1},
            priority=10,
            status="active",
            region="local",
        )
    )
    if container.model_router is not None:
        container.model_router.registry = container.model_registry
    return route_key


def _right_hand_payload(route_key: str) -> dict:
    return {
        "tenant_id": "right-hand",
        "user_id": "7",
        "project_id": "123",
        "raw_prompt": "hello",
        "product": "tokenhub.text",
        "model": "right-hand-mock-text",
        "route_key": route_key,
        "parameters": {
            "prompt": "hello",
            "messages": [{"role": "user", "content": "hello"}],
        },
        "capability_code": "chat",
        "binding_code": "default",
        "options": {
            "right_hand_media_type": "TEXT",
            "right_hand_task_id": 42,
            "right_hand_model_code": "right-hand-mock-text",
            "right_hand_protocol": "chat",
            "right_hand_api_suffix": "/chat/completions",
            "right_hand_api_version": None,
        },
    }


def test_right_hand_payload_runs_heart_generation_synchronously_without_async_mode(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    route_key = _add_mock_route(app)
    headers = {
        "Authorization": f"Bearer {SERVICE_TOKEN}",
        "X-Tenant-Id": "right-hand",
        "Idempotency-Key": "right-hand-42",
    }
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            headers=headers,
            json=_right_hand_payload(route_key),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        # Fields consumed by RightHand HeartOrchestrationService.mapResponse.
        assert body["status"].startswith("succeeded")
        assert body["task_id"]
        assert body["result"]["content"]
        assert body["result"]["artifact_uri"]
        assert body["routing"]["selected_provider"] == "mock"
        container = app.state.container
        db = container.db
        assert container.task_engine.mode == "synchronous"
        assert db.fetchone("SELECT COUNT(*) AS n FROM generation_pending")["n"] == 0
        generation = db.fetchone(
            "SELECT tenant_id, user_id, project_id, status FROM generation_task WHERE task_id = ?",
            (body["task_id"],),
        )
        assert generation["tenant_id"] == "right-hand"
        assert generation["user_id"] == "7"
        assert generation["project_id"] == "123"
        assert generation["status"] == "succeeded"
        assert db.fetchone("SELECT COUNT(*) AS n FROM quality_evaluation")["n"] >= 1
        assert db.fetchone("SELECT COUNT(*) AS n FROM memory_write_event")["n"] >= 1
        replayed = client.post(
            "/api/v1/generation/tasks",
            headers=headers,
            json=_right_hand_payload(route_key),
        )
        assert replayed.status_code == 200, replayed.text
        assert replayed.headers.get("Idempotency-Replayed") == "true"
        assert replayed.json()["task_id"] == body["task_id"]
        assert db.fetchone(
            "SELECT COUNT(*) AS n FROM task_run WHERE tenant_id = 'right-hand'"
        )["n"] == 1

    # A non-RightHand caller without the service token is still rejected.
    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/generation/tasks",
            json=_right_hand_payload(route_key),
        )
        assert denied.status_code == 401
        assert denied.json()["error"]["code"] == "auth_required"
