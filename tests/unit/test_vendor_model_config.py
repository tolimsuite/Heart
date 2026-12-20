from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.capabilities.generation.prompt.parser import PromptParser
from app.capabilities.generation.routing.router import DefaultModelRouter
from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.models.model_registry import ModelEntry, ModelRegistry
from app.domain.models.model_routing import RoutingContext, RoutingRequirements
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.status import DegradationTracker

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_tokenhub_registry_files_replace_single_registry() -> None:
    files = {path.name for path in (ROOT / "configs" / "models").glob("registry*.json")}
    assert len(files) == 23
    assert all(name.startswith("registry.tokenhub.") for name in files)
    assert "registry.json" not in files
    assert "registry.tencent.json" not in files


def test_tokenhub_catalog_has_complete_modality_and_pricing(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path), DegradationTracker())
    assert registry.degraded is False
    assert registry.source == "config"
    assert len(registry.models) == 175
    for entry in registry.models:
        assert entry.provider == "tencent"
        assert entry.modality
        assert entry.task
        assert entry.price.get("charging")
        assert entry.rate_limit
        assert entry.capability_definitions
        assert all(definition.parameters for definition in entry.capability_definitions)
        assert entry.upstream is not None
        assert entry.upstream.base_url == "https://tokenhub.tencentmaas.com/v1"
        assert entry.upstream.api_key_env == "TENCENT_API_KEY"


def test_vendor_harness_files_load_by_product_and_raw_prompt_is_rendered(
    tmp_path: Path,
) -> None:
    app = create_app(_settings(tmp_path))
    expected = {
        "tokenhub.text": "tencent",
        "tokenhub.image": "tencent",
        "tokenhub.video": "tencent",
        "tokenhub.audio": "tencent",
        "tokenhub.3d": "tencent",
        "tokenhub.embedding": "tencent",
        "seedance_mock": "mock",
    }
    with TestClient(app) as client:
        engine = client.app.state.container.harness_engine
        for product, provider in expected.items():
            profile = engine.load_profile(product)
            assert profile.product == product
            assert profile.provider == provider

        registry = client.app.state.container.model_registry
        assert len(registry.models) == 175
        assert all(entry.harness_product in expected for entry in registry.models)
        assert {entry.harness_product for entry in registry.models} == set(expected) - {"seedance_mock"}
        schema = PromptParser().parse("请用一句话介绍右手 AI")
        rendered = engine.render(schema, engine.load_profile("tokenhub.text"))
        assert "请用一句话介绍右手 AI" in rendered.rendered_prompt
        assert rendered.rendered_prompt != schema.raw_prompt


def test_non_generation_tasks_are_not_candidates_for_generation_routing() -> None:
    registry = ModelRegistry(
        version="test",
        models=[
            ModelEntry(
                provider="tencent",
                model_name="kinfra-text-embedding-0.6b",
                route_key="tencent:embedding-test",
                task="text_embedding",
                capabilities={"max_duration_ms": 60000},
            )
        ],
    )
    router = DefaultModelRouter(registry=registry, strategy="quality")

    decision = router.select(
        RoutingContext(
            tenant_id="t",
            user_id="u",
            preferred_route_key="tencent:embedding-test",
            requirements=RoutingRequirements(duration_ms=5000),
        )
    )

    assert decision.selected is None
    assert decision.candidates == []