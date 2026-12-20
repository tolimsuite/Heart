from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.capabilities.generation.routing.router import DefaultModelRouter
from app.capabilities.generation.prompt.parser import PromptParser
from app.core.config.settings import Settings
from app.domain.models.model_registry import ModelEntry, ModelRegistry
from app.domain.models.model_routing import RoutingContext, RoutingRequirements
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.status import DegradationTracker
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
REQUESTED_MODELS = {
    "qwen3.7-text-embedding-flash": "qwen",
    "qwen3-vl-embedding": "qwen",
    "qwen3.7-text-rerank": "qwen",
    "qwen-audio-3.1-tts-flash": "qwen",
    "happywan-prime": "qwen",
    "happywan": "qwen",
    "wan3.0-video-prime": "qwen",
    "wan3.0-video": "qwen",
    "minimax-video-h3": "minimax",
    "minimax-video-h3-max": "minimax",
    "minimax-video-h3-highspeed": "minimax",
    "minimax-video-h3-lite": "minimax",
    "minimax-image-h3": "minimax",
    "minimax-image-h3-highspeed": "minimax",
    "kling-video-v4-flash": "kling",
    "kling-video-v4.5-preview": "kling",
    "doubao-seedream-5-5-261028": "seedream",
    "doubao-seedream-5-0-flash-260915": "seedream",
    "doubao-seedream-5-0-pro-260628": "seedream",
    "hy-image-v3.5-preview": "tencent",
    "wand-asr-v1": "tencent",
    "deepseek-flash": "deepseek",
    "glm-5.3-flash": "zhipu",
}
ALWAYS_ON = {
    "qwen3.7-text-embedding-flash",
    "qwen3-vl-embedding",
    "qwen3.7-text-rerank",
    "wand-asr-v1",
    "kinfra-text-embedding-0.6b",
    "kinfra-text-embedding-4b",
    "kinfra-vl-embedding-2b",
    "kinfra-vl-embedding-8b",
    "hy-asr-3.0",
    "hy-asr-3.0-preview",
    "tenlai-asr-v1.0",
}
VENDOR_FILES = {
    "registry.qwen.json",
    "registry.minimax.json",
    "registry.kling.json",
    "registry.deepseek.json",
    "registry.zhipu.json",
    "registry.volcengine.json",
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def test_vendor_registry_files_replace_single_registry() -> None:
    files = {path.name for path in (ROOT / "configs" / "models").glob("registry*.json")}
    assert VENDOR_FILES <= files
    assert "registry.json" not in files
    assert "registry.tencent.json" not in files
    assert len([f for f in files if f.startswith("registry.tokenhub.")]) == 22


def test_requested_models_are_adapted_with_vendor_modality_and_availability(
    tmp_path: Path,
) -> None:
    registry = load_model_registry(_settings(tmp_path), DegradationTracker())
    assert registry.degraded is False
    assert registry.source == "config"
    entries = {}
    for model_name, provider in REQUESTED_MODELS.items():
        matches = [
            entry
            for entry in registry.models
            if entry.model_name == model_name and entry.provider == provider
        ]
        assert matches, (model_name, provider)
        entries[model_name] = matches[0]
    for model_name, provider in REQUESTED_MODELS.items():
        assert model_name in entries, model_name
        assert entries[model_name].provider == provider
        assert entries[model_name].modality
        assert entries[model_name].task
        assert entries[model_name].price
        assert entries[model_name].rate_limit

    assert {entry.model_name for entry in registry.models if entry.availability == "always_on"} == ALWAYS_ON
    assert entries["qwen-audio-3.1-tts-flash"].availability == "on_demand"
    assert entries["qwen3-vl-embedding"].modality == "multimodal"
    assert 2560 in entries["qwen3-vl-embedding"].capabilities.dimensions
    assert entries["qwen3.7-text-rerank"].task == "text_rerank"
    assert entries["wand-asr-v1"].task == "speech_recognition"
    assert entries["minimax-video-h3-highspeed"].capabilities.resolutions == ["480p", "768p"]
    assert entries["glm-5.3-flash"].capabilities.context_length == 1_000_000
    assert entries["happywan-prime"].provider == entries["wan3.0-video"].provider == "qwen"
    assert len({entry.route_key for entry in registry.models}) == len(registry.models)
    assert entries["qwen3.7-text-embedding-flash"].upstream.base_url == "https://dashscope.aliyuncs.com/api/v1"
    assert entries["qwen3.7-text-embedding-flash"].upstream.base_url_env is None
    assert all(
        entries[name].upstream.base_url.startswith("https://")
        and entries[name].upstream.api_key_env
        and entries[name].upstream.base_url_env is None
        for name in REQUESTED_MODELS
    )


def test_vendor_harness_files_load_by_product_and_raw_prompt_is_rendered(
    tmp_path: Path,
) -> None:
    app = create_app(_settings(tmp_path))
    expected = {
        "qwen.video": "qwen",
        "minimax.video": "minimax",
        "minimax.image": "minimax",
        "kling.video": "kling",
        "seedream.image": "seedream",
        "tencent.image": "tencent",
        "deepseek.text": "deepseek",
        "zhipu.text": "zhipu",
        "doubao.text": "doubao",
        "seedance.video": "seedance",
        "seedance_mock": "mock",
    }
    with TestClient(app) as client:
        engine = client.app.state.container.harness_engine
        for product, provider in expected.items():
            profile = engine.load_profile(product)
            assert profile.product == product
            assert profile.provider == provider

        schema = PromptParser().parse("请用一句话介绍右手 AI")
        rendered = engine.render(schema, engine.load_profile("deepseek.text"))
        assert "请用一句话介绍右手 AI" in rendered.rendered_prompt
        assert rendered.rendered_prompt != schema.raw_prompt


def test_non_generation_tasks_are_not_candidates_for_generation_routing() -> None:
    registry = ModelRegistry(
        version="test",
        models=[
            ModelEntry(
                provider="qwen",
                model_name="qwen3.7-text-embedding-flash",
                route_key="qwen:embedding-test",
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
            preferred_route_key="qwen:embedding-test",
            requirements=RoutingRequirements(duration_ms=5000),
        )
    )

    assert decision.selected is None
    assert decision.candidates == []