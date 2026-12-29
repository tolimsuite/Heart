from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.capabilities.generation.prompt.harness import stable_bucket
from app.core.config.settings import Settings
from app.core.container import build_container
from app.domain.errors import ProviderFailure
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


def test_v32_management_endpoints_and_default_generation(client) -> None:
    health = client.get("/health").json()
    for name in (
        "model_registry",
        "model_routing",
        "circuit_breaker",
        "quota",
        "harness_selector",
    ):
        assert name in health["backends"]
        assert health["backends"][name]["degraded"] is False
    assert health["degraded"] is False
    assert health["model_routing"]["enabled"] is False
    assert "circuit_breaker" in health

    registry_response = client.get("/api/v1/models/registry")
    assert registry_response.status_code == 200
    registry = registry_response.json()
    assert registry["routing_enabled"] is False
    assert registry["degraded"] is False
    assert registry["count"] >= 3
    providers = {item["provider"] for item in registry["models"]}
    assert providers == {"tencent"}
    for item in registry["models"]:
        assert {
            "provider",
            "model_name",
            "capabilities",
            "price",
            "rate_limit",
            "region",
            "version",
            "status",
            "priority",
        }.issubset(item)
        assert {
            "max_duration_ms",
            "resolutions",
            "aspect_ratios",
            "supports_audio",
            "supports_reference_image",
            "supports_first_last_frame",
        }.issubset(item["capabilities"])

    profiles_response = client.get("/api/v1/harness/profiles")
    assert profiles_response.status_code == 200
    profiles = profiles_response.json()
    assert profiles["count"] >= 1
    first_profile = profiles["items"][0]
    assert first_profile["product"] == "seedance_mock"
    assert first_profile["version"] == "v1"
    assert first_profile["harness_version"] == "v1"
    assert first_profile["status"] == "active"
    assert "capabilities" in first_profile and "prompt_template" in first_profile

    generation = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
    )
    assert generation.status_code == 200, generation.text
    body = generation.json()
    required = {
        "task_id",
        "trace_id",
        "status",
        "enhanced_prompt",
        "memory_refs",
        "quality_result",
        "result",
        "harness",
        "provider_input",
        "precheck",
        "memory_write",
    }
    assert required.issubset(body)
    assert body["status"] == "succeeded"
    assert body["degraded"] is False
    assert body["harness_version"] == "v1"
    assert body["routing"]["enabled"] is False
    assert body["routing"]["selected_provider"] == "mock"
    assert body["routing"]["selected_model"] == "seedance-mock-v1"
    assert body["routing"]["reason"] == "legacy_provider_selection"
    assert body["quota_state"]["enabled"] is False
    assert "routing_reason" in body["provider_telemetry"]
    assert body["provider_input"]["raw_prompt_passthrough"] is True

    task = client.get(f"/api/v1/tasks/{body['task_id']}").json()
    assert task["generation"]["routing"]["selected_provider"] == "mock"
    assert task["generation"]["harness_selection"]["reason"] == "active"
    assert task["generation"]["quota_state"]["enabled"] is False
    assert task["output"]["routing"]["selected_provider"] == "mock"

    container = client.app.state.container
    run = container.db.fetchone(
        """
        SELECT harness_profile_id, harness_status, selection_json, harness_version
          FROM prompt_enhancement_run WHERE task_id = ?
        """,
        (body["task_id"],),
    )
    assert run and run["harness_profile_id"]
    assert run["harness_status"] == "active"
    assert json.loads(run["selection_json"])["reason"] == "active"
    generation_row = container.db.fetchone(
        "SELECT routing_json, harness_selection_json, harness_version "
        "FROM generation_task WHERE task_id = ?",
        (body["task_id"],),
    )
    assert json.loads(generation_row["routing_json"])["selected_provider"] == "mock"
    assert json.loads(generation_row["harness_selection_json"])["reason"] == "active"

    audit = client.get(f"/api/v1/tasks/{body['task_id']}/audit").json()
    actions = [event["action"] for event in audit["events"]]
    assert "model.route.selected" in actions
    selected_event = next(
        event for event in audit["events"] if event["action"] == "model.route.selected"
    )
    assert selected_event["detail"]["selected_provider"] == "mock"
    completed = next(
        event for event in audit["events"] if event["action"] == "provider.call.completed"
    )
    assert completed["detail"]["routing_reason"] == "legacy_provider_selection"

    usage = client.get("/api/v1/quota/usage", params={"tenant_id": "tenant_demo"}).json()
    assert usage["enabled"] is False
    assert usage["usage"]["calls"] >= 1
    assert usage["usage"]["tokens"] > 0
    assert usage["usage"]["duration_ms"] == 5000


def test_model_routing_enabled_default_local_falls_back_mock_degraded(
    tmp_path: Path,
) -> None:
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
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "succeeded_with_suspect"
        assert body["degraded"] is True
        assert body["routing"]["enabled"] is True
        assert body["routing"]["strategy"] == "quality"
        assert body["routing"]["selected_provider"] == "mock"
        assert body["routing"]["degraded"] is True
        assert body["routing"]["degradation_reason"] == "no_eligible_model"
        selection_attempts = body["routing"]["selection_attempts"]
        reasons = {
            attempt["provider"]: attempt["reason"] for attempt in selection_attempts
        }
        assert "mock" not in reasons
        assert "doubao" not in reasons
        assert "seedance" not in reasons
        assert reasons["tencent"] in {
            "provider_unconfigured",
            "capability_mismatch",
        }
        audit = client.get(f"/api/v1/tasks/{body['task_id']}/audit").json()
        assert any(e["action"] == "model.route.selected" for e in audit["events"])


class _FailingFakeProvider(ProviderAdapter):
    provider_name = "fakea"
    configured = True
    health = "healthy"
    capabilities = {}

    def __init__(self) -> None:
        self.calls = 0

    def invoke(self, request):
        self.calls += 1
        raise ProviderFailure(
            "fake primary unavailable",
            provider=self.provider_name,
            code="provider_http_error",
            retryable=True,
        )


class _OkFakeProvider(ProviderAdapter):
    provider_name = "fakeb"
    configured = True
    health = "healthy"
    capabilities = {}

    def __init__(self) -> None:
        self.calls = []
        self._mock = MockProvider()

    def invoke(self, request):
        self.calls.append(request)
        base = self._mock.invoke(request)
        # Include the positive prompt context (before negative constraints) so
        # the non-mock provider passes FastGate keyword coverage.
        positive_context = request.prompt.split("Negative constraints")[0][:2000]
        return ProviderResponse(
            content=f"{base.content}\n{positive_context}",
            artifact_uri=base.artifact_uri,
            provider=self.provider_name,
            model_version=request.model,
            metadata=base.metadata,
        )


def _fake_registry() -> ModelRegistry:
    capabilities = ModelCapabilities(
        max_duration_ms=60_000,
        min_duration_ms=1_000,
        resolutions=["720p", "1080p"],
        aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
        supports_audio=True,
        supports_reference_image=True,
        supports_first_last_frame=True,
    )
    return ModelRegistry(
        version="test",
        models=[
            ModelEntry(
                provider="fakea",
                model_name="fake-a-v1",
                capabilities=capabilities,
                price={"per_second": 0.05},
                priority=100,
            ),
            ModelEntry(
                provider="fakeb",
                model_name="fake-b-v1",
                capabilities=capabilities,
                price={"per_second": 0.01},
                priority=50,
            ),
            ModelEntry(
                provider="mock",
                model_name="seedance-mock-v1",
                capabilities=capabilities,
                price={"per_second": 0.0},
                priority=10,
            ),
        ],
    )


class _RaisingFakeProvider(ProviderAdapter):
    configured = True
    health = "healthy"
    capabilities = {}

    def __init__(
        self,
        provider_name: str,
        *,
        code: str,
        status_code: int,
        failure_mode: str,
        message: str,
    ) -> None:
        self.provider_name = provider_name
        self.code = code
        self.status_code = status_code
        self.failure_mode = failure_mode
        self.message = message
        self.calls = 0

    def invoke(self, request):
        self.calls += 1
        raise ProviderFailure(
            self.message,
            provider=self.provider_name,
            code=self.code,
            status_code=self.status_code,
            failure_mode=self.failure_mode,
            retryable=True,
        )


def _registry_for_providers(*providers: str) -> ModelRegistry:
    capabilities = ModelCapabilities(
        max_duration_ms=60_000,
        min_duration_ms=1_000,
        resolutions=["720p", "1080p"],
        aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
        supports_audio=True,
        supports_reference_image=True,
        supports_first_last_frame=True,
    )
    return ModelRegistry(
        version="test",
        models=[
            ModelEntry(
                provider=provider,
                model_name=f"{provider}-v1",
                capabilities=capabilities,
                price={"per_second": 0.01},
                priority=100 - index * 10,
            )
            for index, provider in enumerate(providers)
        ],
    )


def test_routing_all_provider_timeouts_returns_provider_timeout_504(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, model_routing_enabled=True))
    with TestClient(app) as client:
        container = app.state.container
        timeout_provider = _RaisingFakeProvider(
            "slow",
            code="provider_timeout",
            status_code=504,
            failure_mode="provider_timeout",
            message="provider request timed out",
        )
        container.provider_registry.register(timeout_provider)
        registry = _registry_for_providers("slow")
        container.model_router.registry = registry
        container.model_registry = registry

        prompt = "雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，电影感，5秒，16:9"
        response = client.post("/api/v1/generation/tasks", json={"raw_prompt": prompt})

        assert response.status_code == 504, response.text
        error = response.json()["error"]
        assert error["code"] == "provider_timeout"
        assert error["message"] == "provider request timed out"
        attempts = [
            attempt
            for attempt in error["details"]["attempts"]
            if attempt["status"] == "failed"
        ]
        assert [attempt["reason"] for attempt in attempts] == ["provider_timeout"]
        last_error = error["details"]["last_error"]
        assert last_error["code"] == "provider_timeout"
        assert last_error["failure_modes"] == ["provider_timeout"]
        assert timeout_provider.calls == 1


def test_routing_mixed_timeout_and_unavailable_stays_provider_unavailable_503(
    tmp_path: Path,
) -> None:
    app = create_app(_settings(tmp_path, model_routing_enabled=True))
    with TestClient(app) as client:
        container = app.state.container
        timeout_provider = _RaisingFakeProvider(
            "slow",
            code="provider_timeout",
            status_code=504,
            failure_mode="provider_timeout",
            message="provider request timed out",
        )
        unavailable_provider = _RaisingFakeProvider(
            "down",
            code="provider_unavailable",
            status_code=502,
            failure_mode="provider_unavailable",
            message="provider request failed",
        )
        container.provider_registry.register(timeout_provider)
        container.provider_registry.register(unavailable_provider)
        registry = _registry_for_providers("slow", "down")
        container.model_router.registry = registry
        container.model_registry = registry

        prompt = "雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，电影感，5秒，16:9"
        response = client.post("/api/v1/generation/tasks", json={"raw_prompt": prompt})

        assert response.status_code == 503, response.text
        error = response.json()["error"]
        assert error["code"] == "provider_unavailable"
        failed_attempts = [
            attempt
            for attempt in error["details"]["attempts"]
            if attempt["status"] == "failed"
        ]
        assert {attempt["reason"] for attempt in failed_attempts} == {
            "provider_timeout",
            "provider_unavailable",
        }
        assert error["details"]["last_error"]["code"] == "provider_unavailable"
        assert timeout_provider.calls == 1
        assert unavailable_provider.calls == 1


def test_routing_fallback_circuit_breaker_and_prompt_fidelity(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        model_routing_enabled=True,
        circuit_breaker_enabled=True,
        circuit_breaker_failure_threshold=2,
        circuit_breaker_cooldown_seconds=60,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        container = app.state.container
        primary = _FailingFakeProvider()
        secondary = _OkFakeProvider()
        container.provider_registry.register(primary)
        container.provider_registry.register(secondary)
        registry = _fake_registry()
        container.model_router.registry = registry
        container.model_registry = registry

        prompt = "雨夜上海街头，穿红色风衣的女孩撑伞走过霓虹灯，电影感，5秒，16:9"
        first_response = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": prompt}
        )
        assert first_response.status_code == 200, first_response.text
        first = first_response.json()
        assert first["routing"]["selected_provider"] == "fakeb"
        assert first["routing"]["route_target_provider"] == "fakeb"
        assert first["routing"]["reason"].startswith("fallback_after_failure:fakea")
        statuses = [a["status"] for a in first["routing"]["attempts"]]
        assert statuses == ["failed", "success"]
        assert first["degraded"] is True
        assert first["status"] == "succeeded_with_suspect"
        assert primary.calls == 1 and len(secondary.calls) == 1

        request = secondary.calls[0]
        assert set(request.model_dump()) == {
            "task_id",
            "trace_id",
            "provider",
            "model",
            "prompt",
            "params",
            "metadata",
        }
        assert "raw_prompt" not in request.model_dump()
        assert request.provider == "fakeb"
        assert request.model == "fake-b-v1"
        assert request.prompt == prompt
        assert first["provider_input"]["raw_prompt_passthrough"] is True

        second = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": prompt}
        ).json()
        assert second["routing"]["selected_provider"] == "fakeb"
        assert primary.calls == 2
        assert second["routing"]["degraded"] is True

        health = client.get("/health").json()
        circuits = health["circuit_breaker"]["circuits"]
        assert circuits["fakea:fake-a-v1"]["state"] == "open"
        assert circuits["fakea:fake-a-v1"]["failure_count"] == 2
        assert health["backends"]["circuit_breaker"]["degraded"] is True
        assert "fakea:fake-a-v1" in (
            health["backends"]["circuit_breaker"]["reason"] or ""
        )

        third = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": prompt}
        ).json()
        assert third["routing"]["selected_provider"] == "fakeb"
        assert primary.calls == 2  # open circuit skipped the primary
        attempts = third["routing"]["selection_attempts"]
        skipped = next(a for a in attempts if a["provider"] == "fakea")
        assert skipped["reason"] == "circuit_open:open"

        second_audit = client.get(
            f"/api/v1/tasks/{second['task_id']}/audit"
        ).json()
        assert any(
            event["action"] == "provider.circuit.open"
            for event in second_audit["events"]
        )
        rows = container.db.fetchall(
            "SELECT action, detail_json FROM audit_log "
            "WHERE action = 'provider.circuit.open'"
        )
        assert rows
        assert "fakea:fake-a-v1" in rows[-1]["detail_json"]
        assert "raw_prompt" not in rows[-1]["detail_json"]


def test_quota_enforcement_and_fallback_to_mock(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        quota_enforcement_enabled=True,
        quota_max_tokens=1,
        quota_max_calls=100,
        quota_fallback_to_mock=False,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        )
        assert first.status_code == 200, first.text

        usage = client.get(
            "/api/v1/quota/usage", params={"tenant_id": "tenant_demo"}
        ).json()
        assert usage["enabled"] is True
        assert usage["limits"]["max_tokens"] == 1
        assert usage["usage"]["calls"] == 1
        assert usage["usage"]["tokens"] > 1
        assert usage["usage"]["duration_ms"] == 5000
        assert usage["exceeded"] is True

        blocked = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        )
        assert blocked.status_code == 429
        error = blocked.json()["error"]
        assert error["code"] == "quota_exceeded"
        assert error["details"]["quota_state"]["exceeded"] is True
        assert error["details"]["quota_state"]["reason"].startswith(
            "quota_exceeded:tenant:"
        )

        container = app.state.container
        audit_rows = container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'model.route.quota_exceeded'"
        )
        assert audit_rows
        # No additional usage was recorded for the blocked request.
        after = client.get(
            "/api/v1/quota/usage", params={"tenant_id": "tenant_demo"}
        ).json()
        assert after["usage"]["calls"] == 1

        fallback_app = create_app(
            _settings(
                tmp_path,
                quota_enforcement_enabled=True,
                quota_max_tokens=1,
                quota_max_calls=100,
                quota_fallback_to_mock=True,
            )
        )
        with TestClient(fallback_app) as fallback_client:
            allowed = fallback_client.post(
                "/api/v1/generation/tasks",
                json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
            )
            assert allowed.status_code == 200, allowed.text
            body = allowed.json()
            assert body["status"] == "succeeded_with_suspect"
            assert body["degraded"] is True
            assert body["routing"]["reason"] == "quota_fallback_mock"
            assert body["routing"]["selected_provider"] == "mock"
            assert body["quota_state"]["exceeded"] is True


def test_harness_canary_override_compare_rollback_and_fallback(tmp_path: Path) -> None:
    settings = _settings(tmp_path, harness_grayscale_enabled=False)
    app = create_app(settings)
    with TestClient(app) as client:
        container = app.state.container
        v1 = container.harness_engine.select("seedance_mock").profile
        v1_payload = client.get("/api/v1/harness/profiles").json()["items"][0]
        assert v1_payload["version"] == "v1"

        v2_payload = dict(v1_payload)
        v2_payload.update(
            {
                "id": "harness_v2_integration",
                "version": "v2",
                "harness_version": "v2",
                "status": "canary",
                "scope_type": "global",
                "rollout_ratio": 0.5,
                "model_name": "seedance-1-0-pro",
                "prompt_template": v2_payload["prompt_template"].replace(
                    "Seedance mock harness", "Seedance mock harness v2"
                ),
                "capabilities": {
                    **v2_payload["capabilities"],
                    "max_duration_ms": 20_000,
                },
            }
        )
        registered = client.post("/api/v1/harness/profiles", json=v2_payload)
        assert registered.status_code == 200, registered.text
        assert registered.json()["status"] == "canary"

        low = high = None
        for index in range(5000):
            candidate = f"canary_user_{index}"
            bucket = stable_bucket(
                "tenant_demo", candidate, "seedance_mock", "v2"
            )
            if bucket < 0.5 and low is None:
                low = candidate
            if bucket >= 0.5 and high is None:
                high = candidate
            if low and high:
                break
        assert low and high

        compare = client.get(
            "/api/v1/harness/profiles/compare",
            params={
                "product": "seedance_mock",
                "from_version": "v1",
                "to_version": "v2",
                "tenant_id": "tenant_demo",
            },
        )
        assert compare.status_code == 200, compare.text
        diff = compare.json()
        assert diff["equal"] is False
        assert {"prompt_template", "status", "rollout_ratio", "model_name"}.issubset(
            set(diff["changed_fields"])
        )
        assert diff["differences"]["status"] == {
            "from": "active",
            "to": "canary",
        }

        disabled_gray = client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": "tenant_demo",
                "user_id": low,
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
            },
        ).json()
        assert disabled_gray["harness_version"] == "v1"
        assert disabled_gray["harness_selection"]["reason"] == "active"

        override = client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": "tenant_demo",
                "user_id": high,
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
                "options": {"harness_version": "v2"},
            },
        ).json()
        assert override["harness_version"] == "v2"
        assert override["harness_selection"]["reason"] == "override"

        # Explicit status switching via the activate endpoint.
        activated = client.post(
            f"/api/v1/harness/profiles/{v1_payload['id']}/rollback",
            params={"tenant_id": "tenant_demo"},
        )
        assert activated.status_code == 200, activated.text
        assert activated.json()["status"] == "active"
        after_rollback = client.get(
            "/api/v1/harness/profiles",
            params={"product": "seedance_mock", "tenant_id": "tenant_demo"},
        ).json()["items"]
        v2_row = next(item for item in after_rollback if item["version"] == "v2")
        assert v2_row["status"] == "deprecated"

    gray_app = create_app(
        _settings(tmp_path, harness_grayscale_enabled=True)
    )
    with TestClient(gray_app) as gray_client:
        low_body = gray_client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": "tenant_demo",
                "user_id": low,
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
            },
        ).json()
        assert low_body["harness_version"] == "v1"

        # Re-create a fresh canary version and verify deterministic rollout.
        v2_again = dict(v2_payload)
        v2_again["id"] = "harness_v2_canary2"
        v2_again["version"] = "v2c"
        v2_again["harness_version"] = "v2c"
        v2_again["status"] = "canary"
        v2_again["rollout_ratio"] = 1.0
        created = gray_client.post("/api/v1/harness/profiles", json=v2_again)
        assert created.status_code == 200, created.text
        canary_body = gray_client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": "tenant_demo",
                "user_id": low,
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
            },
        ).json()
        assert canary_body["harness_version"] == "v2c"
        assert canary_body["harness_selection"]["reason"] == "canary"
        task = gray_client.get(
            f"/api/v1/tasks/{canary_body['task_id']}"
        ).json()
        assert task["generation"]["harness_selection"]["reason"] == "canary"
        assert task["generation"]["harness_selection"]["harness_version"] == "v2c"
        selected = gray_client.app.state.container.harness_engine.select(
            "seedance_mock", tenant_id="tenant_demo", user_id=high
        )
        assert selected.profile.version == "v2c"  # ratio 1.0 selects all users

        # Disable all eligible versions -> fallback default marked degraded.
        profiles = gray_client.get(
            "/api/v1/harness/profiles",
            params={"product": "seedance_mock", "tenant_id": "tenant_demo"},
        ).json()["items"]
        for item in profiles:
            if item["status"] in {"active", "canary"}:
                response = gray_client.post(
                    f"/api/v1/harness/profiles/{item['id']}/activate",
                    params={"status": "disabled", "tenant_id": "tenant_demo"},
                )
                assert response.status_code == 200, response.text
        fallback_body = gray_client.post(
            "/api/v1/generation/tasks",
            json={
                "tenant_id": "tenant_demo",
                "user_id": low,
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9",
            },
        ).json()
        assert fallback_body["harness_selection"]["degraded"] is True
        assert fallback_body["harness_selection"]["reason"] == "fallback_default"
        assert (
            fallback_body["harness_selection"]["degradation_reason"]
            == "no_available_harness_profile"
        )
        assert fallback_body["degraded"] is True

        # Tenant-scoped versions stay isolated in listing and selection.
        scoped = dict(v2_payload)
        scoped.update(
            {
                "id": "harness_v3_tenant_other",
                "version": "v3",
                "harness_version": "v3",
                "tenant_id": "tenant_other",
                "scope_type": "tenant",
                "status": "active",
                "rollout_ratio": 1.0,
            }
        )
        created_scoped = gray_client.post("/api/v1/harness/profiles", json=scoped)
        assert created_scoped.status_code == 200, created_scoped.text
        demo_list = gray_client.get(
            "/api/v1/harness/profiles",
            params={"product": "seedance_mock", "tenant_id": "tenant_demo"},
        ).json()["items"]
        assert all(item["version"] != "v3" for item in demo_list)
        other_list = gray_client.get(
            "/api/v1/harness/profiles",
            params={"product": "seedance_mock", "tenant_id": "tenant_other"},
        ).json()["items"]
        assert any(item["version"] == "v3" for item in other_list)


def test_model_registry_missing_config_falls_back_builtin_degraded(
    tmp_path: Path,
) -> None:
    settings = _settings(
        tmp_path,
        model_registry_path=str(tmp_path / "missing-registry.json"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        health = client.get("/health").json()
        status = health["backends"]["model_registry"]
        assert status["degraded"] is True
        assert status["effective"] == "builtin"
        assert "registry_fallback" in (status["reason"] or "")
        registry = client.get("/api/v1/models/registry").json()
        assert registry["degraded"] is True
        assert registry["source"] == "builtin"
        assert registry["count"] >= 2
        generation = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9"},
        )
        assert generation.status_code == 200
        assert generation.json()["status"] == "succeeded"


def test_harness_capability_boundary_uses_selected_profile(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        container = app.state.container
        v1 = container.harness_engine.select("seedance_mock").profile
        payload = v1.model_dump()
        payload.update(
            {
                "id": "harness_no_audio",
                "version": "v-no-audio",
                "harness_version": "v-no-audio",
                "status": "active",
                "capabilities": {
                    **payload["capabilities"],
                    "supports_audio": False,
                },
            }
        )
        # Activating the new version deprecates the old active one.
        created = client.post("/api/v1/harness/profiles", json=payload)
        assert created.status_code == 200, created.text
        activated = client.post(
            f"/api/v1/harness/profiles/{payload['id']}/activate"
        )
        assert activated.status_code == 200, activated.text
        response = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "雨夜上海街头，红色风衣女孩，5秒，16:9，有环境声",
            },
        )
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert "audio" in json.dumps(error).lower()
        row = container.db.fetchone(
            "SELECT status FROM product_harness_profile WHERE id = ?",
            (payload["id"],),
        )
        assert row["status"] == "active"


def test_generation_resolution_top_level_wins_over_options(client) -> None:
    response = client.post(
        "/api/v1/generation/tasks",
        json={
            "raw_prompt": "雨夜街头，红色风衣女孩，5秒，16:9",
            "parameters": {
                "resolution": "1080p",
                "options": {"resolution": "720p", "settings": {"resolution": "720p"}},
                "settings": {"resolution": "720p"},
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["harness"]["params"]["resolution"] == "1080p"


def test_generation_resolution_falls_back_to_options(client) -> None:
    response = client.post(
        "/api/v1/generation/tasks",
        json={
            "raw_prompt": "雨夜街头，红色风衣女孩，5秒，16:9",
            "parameters": {"options": {"resolution": "720p"}},
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["harness"]["params"]["resolution"] == "720p"
