from __future__ import annotations

from pathlib import Path

import pytest

from app.capabilities.generation.prompt.harness import HarnessEngine, HarnessProfile, stable_bucket
from app.capabilities.generation.orchestration.orchestrator import _requested_resolution
from app.capabilities.generation.prompt.parser import PromptParser, PromptSchema
from app.capabilities.generation.prompt.harness_admin import HarnessAdminService
from app.capabilities.generation.routing.circuit_breaker import CircuitBreaker
from app.capabilities.generation.routing.quota import QuotaService
from app.capabilities.generation.routing.router import (
    DefaultModelRouter,
    capability_mismatches,
    estimate_cost,
)
from app.core.config.settings import Settings, get_settings
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelEntry,
    ModelRegistry,
    builtin_model_registry,
)
from app.domain.models.model_routing import RoutingContext, RoutingRequirements
from app.infrastructure.persistence.database import Database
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


def test_v32_settings_defaults_and_env_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    assert settings.model_routing_enabled is False
    assert settings.model_routing_strategy == "quality"
    assert settings.circuit_breaker_enabled is False
    assert settings.circuit_breaker_failure_threshold == 3
    assert settings.circuit_breaker_cooldown_seconds == 60
    assert settings.quota_enforcement_enabled is False
    assert settings.quota_window_seconds == 86400
    assert settings.harness_grayscale_enabled is False
    assert settings.prompt_enhancement_enabled is False
    assert settings.prompt_enhancement_include_memory is False
    assert settings.max_prompt_chars == 20_000

    monkeypatch.setenv("MEMORY_GATEWAY_MODEL_ROUTING_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_MODEL_ROUTING_STRATEGY", "cost")
    monkeypatch.setenv("MEMORY_GATEWAY_CIRCUIT_BREAKER_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5")
    monkeypatch.setenv("MEMORY_GATEWAY_CIRCUIT_BREAKER_COOLDOWN_SECONDS", "30")
    monkeypatch.setenv("MEMORY_GATEWAY_QUOTA_ENFORCEMENT_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_QUOTA_WINDOW_SECONDS", "3600")
    monkeypatch.setenv("MEMORY_GATEWAY_HARNESS_GRAYSCALE_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_PROMPT_ENHANCEMENT_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_PROMPT_ENHANCEMENT_INCLUDE_MEMORY", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_MAX_PROMPT_CHARS", "32000")
    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.model_routing_enabled is True
        assert parsed.model_routing_strategy == "cost"
        assert parsed.circuit_breaker_enabled is True
        assert parsed.circuit_breaker_failure_threshold == 5
        assert parsed.circuit_breaker_cooldown_seconds == 30
        assert parsed.quota_enforcement_enabled is True
        assert parsed.quota_window_seconds == 3600
        assert parsed.harness_grayscale_enabled is True
        assert parsed.prompt_enhancement_enabled is True
        assert parsed.prompt_enhancement_include_memory is True
        assert parsed.max_prompt_chars == 32_000
    finally:
        get_settings.cache_clear()


def test_default_registry_covers_all_tokenhub_model_capabilities(
    tmp_path: Path,
) -> None:
    registry = load_model_registry(_settings(tmp_path), DegradationTracker())
    assert registry.degraded is False
    assert registry.source == "config"
    providers = {entry.provider for entry in registry.models}
    assert providers == {"tencent"}
    for entry in registry.models:
        assert entry.model_name
        assert entry.priority >= 0
        assert entry.price
        assert entry.rate_limit
        dumped = entry.capabilities.model_dump()
        for field in (
            "max_duration_ms",
            "resolutions",
            "aspect_ratios",
            "supports_audio",
            "supports_reference_image",
            "supports_first_last_frame",
        ):
            assert field in dumped

    assert builtin_model_registry().models
    assert {entry.provider for entry in builtin_model_registry().models} == {"tencent"}


def test_registry_falls_back_to_builtin_and_marks_degraded(tmp_path: Path) -> None:
    tracker = DegradationTracker()
    settings = _settings(
        tmp_path, model_registry_path=str(tmp_path / "missing-registry.json")
    )
    registry = load_model_registry(settings, tracker)
    assert registry.degraded is True
    assert registry.source == "builtin"
    assert "registry_fallback" in (registry.degradation_reason or "")
    assert registry.models
    status = tracker.get("model_registry")
    assert status is not None and status.degraded is True
    assert status.effective == "builtin"

    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{not-json", encoding="utf-8")
    registry_bad = load_model_registry(
        _settings(tmp_path, model_registry_path=str(bad_path)), DegradationTracker()
    )
    assert registry_bad.degraded is True
    assert registry_bad.models


def _entry(
    provider: str,
    model_name: str,
    *,
    priority: int = 50,
    per_second: float = 0.01,
    per_1k: float = 0.0,
    status: str = "active",
    capabilities: ModelCapabilities | None = None,
) -> ModelEntry:
    return ModelEntry(
        provider=provider,
        model_name=model_name,
        capabilities=capabilities
        or ModelCapabilities(
            max_duration_ms=60_000,
            min_duration_ms=1_000,
            resolutions=["720p", "1080p"],
            aspect_ratios=["16:9"],
            supports_audio=True,
            supports_reference_image=True,
            supports_first_last_frame=True,
        ),
        price={"per_second": per_second, "per_1k_tokens": per_1k},
        rate_limit={"requests_per_minute": 10},
        region="local",
        version="v1",
        status=status,
        priority=priority,
    )


def test_capability_mismatches_cover_required_boundaries() -> None:
    entry = _entry(
        "mock",
        "m",
        capabilities=ModelCapabilities(
            max_duration_ms=5000,
            min_duration_ms=1000,
            resolutions=["720p"],
            aspect_ratios=["16:9"],
            supports_audio=False,
            supports_reference_image=False,
            supports_first_last_frame=False,
        ),
    )
    mismatches = capability_mismatches(
        entry,
        RoutingRequirements(
            duration_ms=9000,
            resolution="1080p",
            aspect_ratio="9:16",
            requires_audio=True,
            requires_reference_image=True,
            requires_first_last_frame=True,
        ),
    )
    joined = " ".join(mismatches)
    assert "duration_ms_exceeds" in joined
    assert "resolution_unsupported" in joined
    assert "aspect_ratio_unsupported" in joined
    assert "audio_not_supported" in joined
    assert "reference_image_not_supported" in joined
    assert "first_last_frame_not_supported" in joined
    assert capability_mismatches(
        entry, RoutingRequirements(duration_ms=5000, resolution="720p")
    ) == []


def test_router_strategies_choose_expected_model() -> None:
    registry = ModelRegistry(
        models=[
            _entry("p_quality", "m-quality", priority=100, per_second=0.09),
            _entry("p_cost", "m-cost", priority=40, per_second=0.001),
            _entry("p_mid", "m-mid", priority=70, per_second=0.03),
        ]
    )
    context = RoutingContext(
        tenant_id="t",
        user_id="u",
        requirements=RoutingRequirements(duration_ms=5000),
    )
    for strategy, expected in (
        ("quality", "p_quality"),
        ("cost", "p_cost"),
        ("availability", "p_quality"),
        ("balanced", "p_mid"),
    ):
        router = DefaultModelRouter(registry=registry, strategy=strategy)
        decision = router.select(context.model_copy(update={"strategy": strategy}))
        assert decision.selected is not None
        assert decision.selected.provider == expected, strategy
        assert len(decision.candidates) == 3
        assert decision.fallbacks

    bad = DefaultModelRouter(registry=registry).select(
        context.model_copy(update={"strategy": "unknown"})
    )
    assert bad.degraded is True
    assert "invalid_routing_strategy" in (bad.degradation_reason or "")
    assert bad.strategy == "quality"


def test_router_skips_capability_mismatch_and_honors_preference() -> None:
    registry = ModelRegistry(
        models=[
            _entry(
                "p_bad",
                "m-bad",
                priority=100,
                capabilities=ModelCapabilities(
                    max_duration_ms=3000,
                    resolutions=["720p"],
                    aspect_ratios=["16:9"],
                    supports_audio=False,
                    supports_reference_image=False,
                    supports_first_last_frame=False,
                ),
            ),
            _entry("p_a", "m-a", priority=50),
            _entry("p_b", "m-b", priority=80),
        ]
    )
    router = DefaultModelRouter(registry=registry)
    decision = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            requirements=RoutingRequirements(
                duration_ms=8000, resolution="1080p", requires_audio=True
            ),
        )
    )
    assert decision.selected is not None and decision.selected.provider == "p_b"
    bad_attempt = next(a for a in decision.attempts if a["provider"] == "p_bad")
    assert bad_attempt["eligible"] is False
    assert bad_attempt["reason"] == "capability_mismatch"
    assert bad_attempt["mismatches"]

    preferred = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            requirements=RoutingRequirements(duration_ms=5000),
            preferred_model="m-a",
        )
    )
    assert preferred.selected is not None
    assert preferred.selected.provider == "p_a"
    assert preferred.selected.preferred is True
    disabled = ModelRegistry(
        models=[_entry("p_disabled", "m-disabled", status="disabled")]
    )
    no_candidate = DefaultModelRouter(registry=disabled).select(
        RoutingContext(tenant_id="t", user_id="u")
    )
    assert no_candidate.selected is None
    assert no_candidate.degraded is True


def test_circuit_breaker_open_half_open_closed_transitions() -> None:
    now = {"value": 0.0}
    opened: list[tuple[str, dict]] = []
    closed: list[str] = []
    breaker = CircuitBreaker(
        enabled=True,
        failure_threshold=2,
        cooldown_seconds=10,
        clock=lambda: now["value"],
        on_open=lambda key, info: opened.append((key, info)),
        on_close=lambda key: closed.append(key),
    )
    assert breaker.allow("p:m") == (True, "closed")
    breaker.record_failure("p:m")
    assert breaker.state("p:m") == "closed"
    breaker.record_failure("p:m")
    assert breaker.state("p:m") == "open"
    assert opened and opened[-1][0] == "p:m"
    assert breaker.allow("p:m") == (False, "open")
    now["value"] = 10.0
    assert breaker.state("p:m") == "half_open"
    assert breaker.allow("p:m") == (True, "half_open")
    breaker.record_failure("p:m")
    assert breaker.state("p:m") == "open"
    now["value"] = 20.0
    assert breaker.allow("p:m") == (True, "half_open")
    breaker.record_success("p:m")
    assert breaker.state("p:m") == "closed"
    assert closed == ["p:m"]
    snapshot = breaker.snapshot()
    assert snapshot["enabled"] is True
    assert snapshot["circuits"]["p:m"]["state"] == "closed"

    disabled = CircuitBreaker(enabled=False, failure_threshold=1)
    for _ in range(5):
        disabled.record_failure("p:m")
    assert disabled.allow("p:m") == (True, "closed")
    assert disabled.state("p:m") == "closed"


def test_router_applies_configured_fallback_chain_order() -> None:
    registry = ModelRegistry(
        models=[
            _entry("p_a", "m-a", priority=100),
            _entry("p_b", "m-b", priority=90),
            _entry("p_c", "m-c", priority=80),
        ]
    )
    router = DefaultModelRouter(registry=registry, strategy="quality")
    decision = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            fallback_chain=["p_c:m-c", "p_b"],
        )
    )
    assert [c.provider for c in decision.candidates] == ["p_a", "p_c", "p_b"]


def test_router_skips_open_circuit_and_availability_prefers_closed() -> None:
    now = {"value": 0.0}
    breaker = CircuitBreaker(
        enabled=True,
        failure_threshold=1,
        cooldown_seconds=10,
        clock=lambda: now["value"],
    )
    registry = ModelRegistry(
        models=[
            _entry("p_high", "m-high", priority=100),
            _entry("p_low", "m-low", priority=50),
        ]
    )
    router = DefaultModelRouter(
        registry=registry, circuit_breaker=breaker, strategy="quality"
    )
    context = RoutingContext(tenant_id="t", user_id="u")
    breaker.record_failure("p_high:m-high")
    decision = router.select(context)
    assert decision.selected is not None and decision.selected.provider == "p_low"
    skipped = next(a for a in decision.attempts if a["provider"] == "p_high")
    assert skipped["eligible"] is False
    assert skipped["reason"] == "circuit_open:open"

    now["value"] = 10.0
    availability = DefaultModelRouter(
        registry=registry, circuit_breaker=breaker, strategy="availability"
    ).select(context)
    assert availability.selected is not None
    assert availability.selected.provider == "p_low"


def test_quota_service_dimensions_and_enforcement(tmp_path: Path) -> None:
    db = Database(tmp_path / "quota.sqlite")
    db.init_schema()
    quota = QuotaService(
        db,
        enabled=True,
        window_seconds=3600,
        max_tokens=1000,
        max_duration_ms=10_000,
        max_calls=100,
    )
    quota.record(
        tenant_id="tenant_demo", user_id="user_a", project_id="p1",
        provider="mock", model="m", tokens=600, duration_ms=6000, status="ok",
    )
    quota.record(
        tenant_id="tenant_demo", user_id="user_b", project_id="p2",
        provider="mock", model="m", tokens=300, duration_ms=2000, status="ok",
    )
    tenant = quota.check(tenant_id="tenant_demo")
    assert tenant["usage"]["tokens"] == 900
    assert tenant["usage"]["calls"] == 2
    assert tenant["exceeded"] is False
    assert tenant["enforced"] is False
    user = quota.check(tenant_id="tenant_demo", user_id="user_a")
    assert user["dimensions"]["user"]["tokens"] == 600
    project = quota.check(tenant_id="tenant_demo", project_id="p2")
    assert project["dimensions"]["project"]["tokens"] == 300
    exceeded = quota.check(tenant_id="tenant_demo", user_id="user_a", project_id="p1")
    quota.record(
        tenant_id="tenant_demo", user_id="user_a", project_id="p1",
        provider="mock", model="m", tokens=200, duration_ms=3000,
    )
    exceeded = quota.check(tenant_id="tenant_demo", user_id="user_a", project_id="p1")
    assert exceeded["exceeded"] is True
    assert exceeded["enforced"] is True
    assert exceeded["dimension"] == "tenant"
    assert exceeded["reason"].startswith("quota_exceeded:tenant:")
    assert exceeded["remaining"]["tokens"] == 0
    assert "api_key" not in str(exceeded).casefold()

    disabled = QuotaService(
        db, enabled=False, max_tokens=1, max_duration_ms=1, max_calls=1
    )
    state = disabled.check(tenant_id="tenant_demo")
    assert state["exceeded"] is True
    assert state["enforced"] is False
    assert disabled.usage(tenant_id="tenant_demo")["limits"]["max_tokens"] == 1


def test_harness_version_selection_bucket_override_and_fallback(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "harness.sqlite")
    db.init_schema()
    engine = HarnessEngine(db, ROOT / "configs" / "harness")
    engine.load_profile("seedance_mock")
    admin = HarnessAdminService(db, engine)
    v1 = engine.select("seedance_mock")
    assert v1.profile.version == "v1"
    assert v1.reason == "active"
    assert v1.degraded is False

    data = v1.profile.model_dump()
    data.update(
        {
            "id": "harness_v2_unit",
            "version": "v2",
            "harness_version": "v2",
            "status": "canary",
            "scope_type": "global",
            "rollout_ratio": 0.5,
            "model_name": "seedance-1-0-pro",
            "prompt_template": data["prompt_template"].replace(
                "Seedance mock harness", "Seedance mock harness v2"
            ),
        }
    )
    registered = admin.register_profile(data)
    assert registered["status"] == "canary"
    assert registered["harness_version"] == "v2"

    low = high = None
    for index in range(2000):
        candidate = f"unit_user_{index}"
        bucket = stable_bucket(
            "tenant_demo", candidate, "seedance_mock", "v2"
        )
        if bucket < 0.5 and low is None:
            low = candidate
        if bucket >= 0.5 and high is None:
            high = candidate
        if low is not None and high is not None:
            break
    assert low and high

    selected_low = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=low,
        grayscale_enabled=True,
    )
    assert selected_low.profile.version == "v2"
    assert selected_low.reason == "canary"
    selected_high = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=high,
        grayscale_enabled=True,
    )
    assert selected_high.profile.version == "v1"
    no_gray = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=low,
        grayscale_enabled=False,
    )
    assert no_gray.profile.version == "v1"
    override = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=high,
        override_version="v2",
        grayscale_enabled=False,
    )
    assert override.profile.version == "v2"
    assert override.reason == "override"

    comparison = admin.compare("seedance_mock", "v1", "v2")
    assert comparison["equal"] is False
    assert "prompt_template" in comparison["changed_fields"]
    assert "status" in comparison["changed_fields"]
    assert comparison["differences"]["status"]["from"] == "active"
    assert comparison["differences"]["status"]["to"] == "canary"

    rolled = admin.rollback(v1.profile.id)
    assert rolled["status"] == "active"
    remaining_v2 = [
        item
        for item in admin.list_profiles(product="seedance_mock")
        if item["version"] == "v2"
    ]
    assert remaining_v2 and remaining_v2[0]["status"] == "deprecated"
    after_rollback = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=low,
        grayscale_enabled=True,
    )
    assert after_rollback.profile.version == "v1"

    admin.set_status(v1.profile.id, "disabled")
    fallback = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id=low,
        grayscale_enabled=True,
    )
    assert fallback.degraded is True
    assert fallback.reason == "fallback_default"
    assert fallback.degradation_reason == "no_available_harness_profile"
    assert fallback.profile.product == "seedance_mock"

    # Tenant-scoped profiles are invisible to other tenants.
    admin.register_profile(
        {
            **data,
            "id": "harness_v3_other_tenant",
            "version": "v3",
            "harness_version": "v3",
            "tenant_id": "tenant_other",
            "scope_type": "tenant",
            "status": "active",
            "rollout_ratio": 1.0,
        }
    )
    demo_listing = admin.list_profiles(
        product="seedance_mock", tenant_id="tenant_demo"
    )
    assert all(item["version"] != "v3" for item in demo_listing)
    other_listing = admin.list_profiles(
        product="seedance_mock", tenant_id="tenant_other"
    )
    assert any(item["version"] == "v3" for item in other_listing)
    other_selected = engine.select(
        "seedance_mock",
        tenant_id="tenant_other",
        user_id="any",
        grayscale_enabled=False,
    )
    assert other_selected.profile.version == "v3"
    demo_selected = engine.select(
        "seedance_mock",
        tenant_id="tenant_demo",
        user_id="any",
        grayscale_enabled=False,
    )
    assert demo_selected.profile.version == "v1"


def test_estimate_cost_uses_duration_and_token_components() -> None:
    entry = _entry("p", "m", per_second=0.02, per_1k=0.001)
    cost = estimate_cost(entry, RoutingRequirements(duration_ms=5000))
    assert cost == pytest.approx(0.101)

def test_harness_preserves_explicit_requested_resolution_over_profile_default(tmp_path: Path) -> None:
    db = Database(tmp_path / "harness-resolution.sqlite")
    db.init_schema()
    engine = HarnessEngine(db, ROOT / "configs" / "harness")
    profile = HarnessProfile(
        product="tokenhub.image",
        version="v1",
        model_version="kling-image-v3",
        provider="tencent",
        capabilities={"resolutions": ["1K", "2K", "4K"], "default_resolution": "2K"},
        prompt_template="image {resolution} {raw_prompt}",
        param_mapping={"resolution": "size"},
    )
    schema = PromptSchema(
        subject="s", scene="s", action="a", camera="c", style="s", lighting="l",
        duration_ms=1000, aspect_ratio="16:9", resolution="1k",
    )
    result = engine.render(schema, profile)
    assert result.params["resolution"] == "1k"
    assert result.metadata["resolution"] == "1k"
    assert "image 1k" in result.rendered_prompt
    # Parentheses below are deliberately separate from the final assertion block.
    default_schema = PromptSchema(
        subject="s", scene="s", action="a", camera="c", style="s", lighting="l",
        duration_ms=1000, aspect_ratio="16:9",
    )
    assert engine.render(default_schema, profile).params["resolution"] == "2K"
    parsed = PromptParser().parse("一只猫", overrides={"resolution": "1k"})
    assert getattr(parsed, "resolution", None) == "1k"

@pytest.mark.parametrize(
    ("parameters", "expected"),
    [
        ({"resolution": "4k"}, "4k"),
        ({"options": {"resolution": "1k"}}, "1k"),
        ({"options": {"settings": {"resolution": "2k"}}}, "2k"),
        ({"settings": {"resolution": "1080p"}}, "1080p"),
        # A present options container must not hide a top-level value.
        (
            {
                "resolution": "4k",
                "options": {"resolution": "1k", "settings": {"resolution": "2k"}},
                "settings": {"resolution": "720p"},
            },
            "4k",
        ),
        ({"options": {"settings": {"resolution": "2k"}}, "settings": {"resolution": "1080p"}}, "2k"),
    ],
)
def test_requested_resolution_fallback_order(parameters, expected) -> None:
    assert _requested_resolution(parameters) == expected


def test_requested_resolution_ignores_blank_values() -> None:
    assert _requested_resolution({"resolution": "  ", "options": {"resolution": "1k"}}) == "1k"
    assert _requested_resolution(None) is None


def test_harness_can_render_without_memory_annotations(tmp_path: Path) -> None:
    db = Database(tmp_path / "harness-memory.sqlite")
    db.init_schema()
    engine = HarnessEngine(db, ROOT / "configs" / "harness")
    profile = HarnessProfile(
        product="tokenhub.image",
        version="v1",
        model_version="kling-image-v3",
        provider="tencent",
        capabilities={},
        prompt_template="Prompt: {raw_prompt}\nReferences: {references}",
    )
    schema = PromptSchema(
        subject="s", scene="s", action="a", camera="c", style="s", lighting="l",
        duration_ms=1000, aspect_ratio="16:9",
        references=[
            {"type": "memory", "summary": "SECRET_MEMORY_SUMMARY"},
            {"type": "reference_image", "uri": "https://example.test/ref.png"},
        ],
    )
    with_memory = engine.render(schema, profile)
    assert "SECRET_MEMORY_SUMMARY" in with_memory.rendered_prompt
    without_memory = engine.render(
        schema, profile, include_memory_references=False
    )
    assert "SECRET_MEMORY_SUMMARY" not in without_memory.rendered_prompt
    assert "reference_image" in without_memory.rendered_prompt
