from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app.api.v1.deps import get_identity
from app.core.config.settings import Settings
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelEntry,
    ModelRegistry,
)
from app.domain.models.provider import ProviderResponse
from app.domain.ports.providers import ProviderAdapter
from app.infrastructure.providers.mock_provider import MockProvider
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "雨夜上海街头，红色风衣女孩，5秒，16:9"
SERVICE_TOKEN = "heart-right-hand-service-token"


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


def _add_identity_route(app) -> None:
    @app.get("/api/v1/_test/identity")
    def _identity(request: Request):
        identity = get_identity(request)
        return {
            "auth_method": identity.auth_method,
            "role": identity.role,
            "tenant_id": identity.tenant_id,
            "user_id": identity.user_id,
            "project_id": identity.project_id,
            "api_key_id": identity.api_key_id,
        }

def _add_mock_route(app) -> str:
    container = app.state.container
    route_key = "test:mock-video"
    entry = ModelEntry(
        provider="mock",
        model_name="test-mock-video",
        route_key=route_key,
        capabilities=ModelCapabilities(
            max_duration_ms=10_000,
            min_duration_ms=1_000,
            resolutions=["720p", "1080p"],
            aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
            supports_audio=True,
            supports_reference_image=True,
            supports_first_last_frame=True,
        ),
        price={"per_second": 0.01, "per_1k_tokens": 0.0},
        rate_limit={"requests_per_minute": 60, "concurrent_jobs": 1},
        priority=10,
        status="active",
        region="local",
    )
    container.model_registry.models.append(entry)
    if container.model_router is not None:
        container.model_router.registry = container.model_registry
    return route_key


def test_model_registry_api_exposes_and_filters_route_key(client) -> None:
    registry = client.get("/api/v1/models/registry")
    assert registry.status_code == 200
    body = registry.json()
    assert body["count"] == len(body["models"]) == len(body["items"])
    assert all(item.get("route_key") for item in body["items"])
    route_keys = {item["model_name"]: item["route_key"] for item in body["items"]}
    assert route_keys["doubao-seed-1-6"] == "volcengine:doubao-seed-1-6"
    assert route_keys["doubao-seedance-2-5-260628"] == "volcengine:doubao-seedance-2-5-260628"
    assert route_keys["doubao-seedance-2-5-flash-261115"] == "volcengine:doubao-seedance-2-5-flash-261115"
    assert route_keys["doubao-seedance-2-0-260128"] == "volcengine:doubao-seedance-2-0-260128"
    assert route_keys["doubao-seedance-2-0-fast-260128"] == "volcengine:doubao-seedance-2-0-fast-260128"
    assert route_keys["doubao-seedance-2-0-mini-260615"] == "volcengine:doubao-seedance-2-0-mini-260615"
    assert route_keys["doubao-seedream-5-5-261028"] == "volcengine:doubao-seedream-5-5-261028"
    assert "mock" not in {item["provider"] for item in body["items"]}
    by_name = {item["model_name"]: item for item in body["items"]}
    assert by_name["doubao-seed-1-6"]["vendor"] == "volcengine"
    assert by_name["qwen3-vl-embedding"]["modality"] == "multimodal"
    assert by_name["qwen3-vl-embedding"]["task"] == "multimodal_embedding"
    assert by_name["qwen3-vl-embedding"]["availability"] == "always_on"
    assert by_name["minimax-video-h3"]["availability"] == "on_demand"
    assert by_name["minimax-video-h3"]["capabilities"]["max_duration_ms"] == 15000
    assert by_name["minimax-video-h3"]["capabilities"]["resolutions"] == ["768p", "2k"]
    assert by_name["qwen3-vl-embedding"]["capabilities"]["dimensions"][0] == 2560

    filtered = client.get(
        "/api/v1/models/registry",
        params={"route_key": "VOLCENGINE:DOUBAO-SEEDANCE-2-5-260628"},
    )
    assert filtered.status_code == 200
    filtered_body = filtered.json()
    assert filtered_body["count"] == 1
    assert filtered_body["models"][0]["model_name"] == "doubao-seedance-2-5-260628"
    assert filtered_body["items"] == filtered_body["models"]

    combined = client.get(
        "/api/v1/models/registry",
        params={
            "route_key": "volcengine:doubao-seedance-2-5-260628",
            "provider": "seedance",
            "status": "active",
        },
    ).json()
    assert combined["count"] == 1
    assert client.get(
        "/api/v1/models/registry",
        params={"route_key": "volcengine:doubao-seedance-2-5-260628", "provider": "doubao"},
    ).json()["count"] == 0
    assert client.get(
        "/api/v1/models/registry",
        params={"route_key": "volcengine:unknown"},
    ).json()["count"] == 0
    assert client.get(
        "/api/v1/models/registry", params={"provider": "seedance"}
    ).json()["count"] == 5


def test_generation_route_key_matching_case_unknown_and_disabled(tmp_path: Path) -> None:
    disabled_app = create_app(_settings(tmp_path / "disabled"))
    disabled_route = _add_mock_route(disabled_app)
    with TestClient(disabled_app) as client:
        explicit = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": disabled_route},
        )
        assert explicit.status_code == 200, explicit.text
        assert explicit.json()["routing"]["preferred_route_key"] == disabled_route

    enabled_app = create_app(_settings(tmp_path / "enabled", model_routing_enabled=True))
    route_key = _add_mock_route(enabled_app)
    with TestClient(enabled_app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": route_key},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["routing"]["enabled"] is True
        assert body["routing"]["selected_provider"] == "mock"
        assert body["routing"]["route_target_provider"] == "mock"
        assert body["routing"]["route_target_model"] == "test-mock-video"
        assert body["routing"]["preferred_route_key"] == route_key
        assert body["result"]["usage"] == {}
        attempts = {
            attempt["provider"]: attempt
            for attempt in body["routing"]["selection_attempts"]
        }
        assert attempts["mock"]["reason"] == "eligible"
        assert attempts["doubao"]["reason"] == "route_key_mismatch"
        assert attempts["seedance"]["reason"] == "route_key_mismatch"

        upper = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": route_key.upper()},
        )
        assert upper.status_code == 200, upper.text
        assert upper.json()["routing"]["selected_provider"] == "mock"

        unknown = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": "test:unknown"},
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "route_key_not_found"


def test_text_generation_via_full_orchestration_without_video_capabilities(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, model_routing_enabled=True))
    route_key = _add_mock_route(app)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "请用一句话问候",
                "product": "deepseek.text",
                "route_key": route_key,
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] in {"succeeded", "succeeded_with_suspect"}
        assert body["routing"]["preferred_route_key"] == route_key
        assert body["harness"]["version"]


def test_route_key_registry_capability_overrides_stale_harness_limit(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, model_routing_enabled=True))
    route_key = _add_mock_route(app)
    with TestClient(app) as client:
        container = app.state.container
        for item in container.model_registry.models:
            if item.route_key == route_key:
                item.capabilities.max_duration_ms = 30000
        response = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": PROMPT,
                "route_key": route_key,
                "duration_ms": 30000,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"].startswith("succeeded")


def test_route_key_does_not_fall_back_to_mock_outside_group(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path,
            model_routing_enabled=True,
            provider_fallback_to_mock=True,
        )
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": "volcengine:doubao-seed-1-6"},
        )
        assert response.status_code == 503, response.text
        error = response.json()["error"]
        assert error["code"] == "provider_unavailable"
        assert error["details"]["routing"]["selected_provider"] is None


def test_service_token_authenticates_generation_and_registry(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path / "app", service_token=SERVICE_TOKEN, auth_enabled=True)
    )
    _add_identity_route(app)
    with TestClient(app) as client:
        headers = {
            "X-API-Key": SERVICE_TOKEN,
            "X-Tenant-Id": "tenant_rh",
            "X-User-Id": "user_rh",
            "X-Project-Id": "project_rh",
        }
        identity_response = client.get("/api/v1/_test/identity", headers=headers)
        assert identity_response.status_code == 200
        identity = identity_response.json()
        assert identity["auth_method"] == "service_token"
        assert identity["role"] == "service"
        assert identity["tenant_id"] == "tenant_rh"
        assert identity["user_id"] == "user_rh"
        assert identity["project_id"] == "project_rh"

        registry = client.get("/api/v1/models/registry", headers=headers)
        assert registry.status_code == 200, registry.text

        bearer_headers = {
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "Idempotency-Key": "rh-generation-1",
        }
        generation = client.post(
            "/api/v1/generation/tasks",
            headers=bearer_headers,
            json={"raw_prompt": PROMPT},
        )
        assert generation.status_code == 200, generation.text
        body = generation.json()
        container = client.app.state.container
        row = container.db.fetchone(
            "SELECT tenant_id, user_id FROM generation_task WHERE task_id = ?",
            (body["task_id"],),
        )
        assert row["tenant_id"] == "tenant_demo"
        assert row["user_id"] == "user_demo"
        replay = client.post(
            "/api/v1/generation/tasks",
            headers=bearer_headers,
            json={"raw_prompt": PROMPT},
        )
        assert replay.status_code == 200, replay.text
        assert replay.headers.get("Idempotency-Replayed") == "true"
        assert replay.json()["task_id"] == body["task_id"]

        missing = client.get("/api/v1/models/registry")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "auth_required"
        for bad_headers in (
            {"X-API-Key": "wrong-service-token"},
            {"Authorization": "Bearer wrong-service-token"},
        ):
            denied = client.get("/api/v1/models/registry", headers=bad_headers)
            assert denied.status_code == 401
            assert denied.json()["error"]["code"] == "auth_required"

class _UsageProvider(ProviderAdapter):
    provider_name = "usagep"
    configured = True
    health = "healthy"
    capabilities = {}

    def __init__(self) -> None:
        self._mock = MockProvider()

    def invoke(self, request):
        base = self._mock.invoke(request)
        positive_context = request.prompt.split("Negative constraints")[0][:2000]
        return ProviderResponse(
            content=f"{base.content}\n{positive_context}",
            artifact_uri=base.artifact_uri,
            provider=self.provider_name,
            model_version=request.model,
            metadata={
                **base.metadata,
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 7,
                    "total_tokens": 18,
                },
            },
        )


def test_generation_response_exposes_provider_usage(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, model_routing_enabled=True))
    with TestClient(app) as client:
        container = client.app.state.container
        container.provider_registry.register(_UsageProvider())
        registry = ModelRegistry(
            version="test",
            models=[
                ModelEntry(
                    provider="usagep",
                    model_name="usage-model-v1",
                    route_key="right-hand.video.usage",
                    capabilities=ModelCapabilities(
                        max_duration_ms=60_000,
                        min_duration_ms=1_000,
                        resolutions=["720p", "1080p"],
                        aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
                        supports_audio=True,
                        supports_reference_image=True,
                        supports_first_last_frame=True,
                    ),
                    price={"per_second": 0.01},
                    priority=100,
                )
            ],
        )
        container.model_router.registry = registry
        container.model_registry = registry
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "route_key": "right-hand.video.usage"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["routing"]["selected_provider"] == "usagep"
        assert body["result"]["usage"] == {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "total_tokens": 18,
        }
        task = client.get(f"/api/v1/tasks/{body['task_id']}").json()
        assert task["output"]["result"]["usage"] == body["result"]["usage"]