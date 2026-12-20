from __future__ import annotations

from pathlib import Path

import pytest

from app.capabilities.generation.response.postprocess import ResponsePostProcessor
from app.capabilities.generation.routing.router import DefaultModelRouter
from app.core.config.settings import Settings, get_settings
from app.domain.errors import GatewayError
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelEntry,
    ModelRegistry,
    builtin_model_registry,
)
from app.domain.models.model_routing import RoutingContext, RoutingRequirements
from app.domain.models.provider import ProviderResponse
from app.domain.models.quality import QualityResult
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.status import DegradationTracker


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


def _entry(
    provider: str,
    model_name: str,
    *,
    route_key: str | None = None,
    priority: int = 50,
    status: str = "active",
    capabilities: ModelCapabilities | None = None,
) -> ModelEntry:
    payload = dict(
        provider=provider,
        model_name=model_name,
        capabilities=capabilities or ModelCapabilities(),
        price={"per_second": 0.01, "per_1k_tokens": 0.0},
        priority=priority,
        status=status,
    )
    if route_key is not None:
        payload["route_key"] = route_key
    return ModelEntry(**payload)


def test_model_entry_route_key_defaults_and_registry_grouping() -> None:
    default = ModelEntry(provider="mock", model_name="seedance-mock-v1")
    assert default.route_key == "mock:seedance-mock-v1"
    assert default.model_dump()["route_key"] == "mock:seedance-mock-v1"

    blank = ModelEntry(provider="doubao", model_name="doubao-seed-1-6", route_key="  ")
    assert blank.route_key == "doubao:doubao-seed-1-6"
    explicit = ModelEntry(
        provider="doubao", model_name="doubao-seed-1-6", route_key=" Right-Hand.Text.Doubao "
    )
    assert explicit.route_key == "Right-Hand.Text.Doubao"

    registry = ModelRegistry(
        models=[
            _entry("a", "one", route_key="Group.Shared"),
            _entry("b", "two", route_key="group.shared"),
            _entry("c", "three", route_key="group.other"),
        ]
    )
    shared = registry.by_route_key("GROUP.SHARED")
    assert {entry.key for entry in shared} == {"a:one", "b:two"}
    assert registry.has_route_key("group.shared") is True
    assert registry.has_route_key("group.missing") is False
    assert registry.by_route_key("") == []
    assert registry.has_route_key("   ") is False
    assert registry.find_provider_model("A", "ONE") is not None


def test_config_registry_is_tokenhub_only_and_builtin_fallback_is_stable(
    tmp_path: Path,
) -> None:
    registry = load_model_registry(_settings(tmp_path), DegradationTracker())
    assert registry.degraded is False
    assert registry.source == "config"
    assert len(registry.models) == 171
    assert {entry.provider for entry in registry.models} == {"tencent"}
    for old_route in (
        "volcengine:doubao-seedance-2-5-260628",
        "deepseek:deepseek-flash",
        "zhipu:glm-5.3-flash",
        "qwen:qwen3.7-text-embedding-flash",
    ):
        assert registry.has_route_key(old_route) is False
    assert registry.has_route_key("TENCENT:MINIMAX-VIDEO-H3-LITE") is True
    assert registry.has_route_key("tencent:unknown") is False
    builtin = {
        (entry.provider, entry.model_name): entry.route_key
        for entry in builtin_model_registry().models
    }
    assert builtin == {
        ("seedance", "doubao-seedance-2-5-260628"): "volcengine:doubao-seedance-2-5-260628",
        ("seedance", "doubao-seedance-2-0-260128"): "volcengine:doubao-seedance-2-0-260128",
    }

def test_router_route_key_filters_candidates_case_insensitively() -> None:
    registry = ModelRegistry(
        models=[
            _entry("p_other", "m-other", route_key="group.other", priority=100),
            _entry("p_a", "m-a", route_key="Right-Hand.Video.Pro", priority=80),
            _entry("p_b", "m-b", route_key="right-hand.video.pro", priority=90),
            _entry("mock", "m-mock", route_key="group.mock", priority=10),
        ]
    )
    router = DefaultModelRouter(registry=registry, strategy="quality")
    decision = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            preferred_route_key="RIGHT-HAND.VIDEO.PRO",
        )
    )
    assert decision.selected is not None
    assert decision.selected.provider == "p_b"
    assert {candidate.provider for candidate in decision.candidates} == {"p_a", "p_b"}
    mismatches = {
        attempt["provider"]: attempt
        for attempt in decision.attempts
        if not attempt["eligible"]
    }
    assert mismatches["p_other"]["reason"] == "route_key_mismatch"
    assert mismatches["mock"]["reason"] == "route_key_mismatch"


def test_router_route_key_unavailable_stays_within_group_and_unknown_fails() -> None:
    registry = ModelRegistry(
        models=[
            _entry("p_disabled", "m-disabled", route_key="group.x", status="disabled"),
            _entry(
                "p_capability",
                "m-capability",
                route_key="group.x",
                capabilities=ModelCapabilities(max_duration_ms=1000),
            ),
            _entry("p_other", "m-other", route_key="group.other", priority=100),
        ]
    )
    router = DefaultModelRouter(registry=registry)
    decision = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            requirements=RoutingRequirements(duration_ms=5000),
            preferred_route_key="group.x",
        )
    )
    assert decision.selected is None
    assert decision.candidates == []
    assert decision.degraded is True
    reasons = {attempt["provider"]: attempt["reason"] for attempt in decision.attempts}
    assert reasons["p_disabled"] == "model_status:disabled"
    assert reasons["p_capability"] == "capability_mismatch"
    assert reasons["p_other"] == "route_key_mismatch"

    with pytest.raises(GatewayError) as exc_info:
        router.select(
            RoutingContext(
                tenant_id="t",
                user_id="u",
                preferred_route_key="group.does-not-exist",
            )
        )
    assert exc_info.value.code == "route_key_not_found"
    assert exc_info.value.status_code == 404


def test_router_without_route_key_keeps_preferred_model_and_default_behavior() -> None:
    registry = ModelRegistry(
        models=[
            _entry("p_high", "m-high", priority=100),
            _entry("p_mid", "m-mid", priority=70),
            _entry("mock", "m-mock", priority=10),
        ]
    )
    router = DefaultModelRouter(registry=registry, strategy="quality")
    default = router.select(RoutingContext(tenant_id="t", user_id="u"))
    assert default.selected is not None and default.selected.provider == "p_high"
    assert len(default.candidates) == 3
    preferred = router.select(
        RoutingContext(tenant_id="t", user_id="u", preferred_model="m-mock")
    )
    assert preferred.selected is not None and preferred.selected.provider == "mock"
    assert len(preferred.candidates) == 3


def test_postprocessor_result_includes_optional_usage() -> None:
    processor = ResponsePostProcessor()
    quality = QualityResult(quality_score=1.0, decision="pass", retry_action="none")
    usage = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
    with_usage = processor.build(
        task_id="task_usage",
        trace_id="trace_usage",
        enhanced_schema={},
        memory_refs=[],
        harness_result={},
        provider_response=ProviderResponse(
            content="ok",
            artifact_uri="local://ok",
            provider="mock",
            model_version="v1",
            metadata={"usage": usage},
        ),
        quality=quality,
    )
    assert with_usage["result"]["usage"] == usage
    assert with_usage["result"]["usage"] is not usage

    without_usage = processor.build(
        task_id="task_usage_empty",
        trace_id="trace_usage_empty",
        enhanced_schema={},
        memory_refs=[],
        harness_result={},
        provider_response=ProviderResponse(
            content="ok",
            artifact_uri="local://ok",
            provider="mock",
            model_version="v1",
            metadata={},
        ),
        quality=quality,
    )
    assert without_usage["result"]["usage"] == {}


def test_service_token_setting_defaults_and_env(monkeypatch, tmp_path: Path) -> None:
    base = _settings(tmp_path)
    assert base.service_token is None
    monkeypatch.delenv("MEMORY_GATEWAY_SERVICE_TOKEN", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().service_token is None
        monkeypatch.setenv("MEMORY_GATEWAY_SERVICE_TOKEN", "   ")
        get_settings.cache_clear()
        assert get_settings().service_token is None
        monkeypatch.setenv("MEMORY_GATEWAY_SERVICE_TOKEN", "svc-secret")
        get_settings.cache_clear()
        assert get_settings().service_token == "svc-secret"
    finally:
        get_settings.cache_clear()