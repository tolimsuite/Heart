from __future__ import annotations

import json
import re
from pathlib import Path

from app.core.config.settings import Settings
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]

SELECTED = {
    "tencent:hy4-flash": ("text", "chat", 500),
    "tencent:minimax-m3": ("multimodal", "chat", 450),
    "tencent:seedream-image-v5.0-flash": ("image", "image_generation", 500),
    "tencent:minimax-video-h3-lite": ("video", "video_generation", 500),
    "tencent:kinfra-text-embedding-0.6b": ("text", "text_embedding", 500),
    "tencent:kinfra-vl-embedding-2b": ("multimodal", "multimodal_embedding", 500),
    "tencent:minimax-speech-2.8-turbo": ("audio", "audio_generation", 500),
    "tencent:hy-asr-3.0": ("audio", "speech_recognition", 500),
    "tencent:mureka-music-v9": ("audio", "audio_generation", 500),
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


def test_cheapest_tokenhub_models_are_added_with_official_pricing(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    by_route = {entry.route_key: entry for entry in registry.models}
    for route_key, (modality, task, priority) in SELECTED.items():
        entry = by_route[route_key]
        assert entry.provider == "tencent"
        assert entry.vendor == "tencent"
        assert entry.modality == modality
        assert entry.task == task
        assert entry.status == "active"
        assert entry.priority == priority
        assert entry.upstream is not None
        assert entry.upstream.base_url == "https://tokenhub.tencentmaas.com/v1"
        assert entry.upstream.api_key_env == "TENCENT_API_KEY"
        assert entry.price["currency"] == "CNY"
        assert "tencent_tokenhub_official" in entry.price["source"]
    assert by_route["tencent:hy4-flash"].price["input"] == 0.5
    assert by_route["tencent:hy4-flash"].price["output"] == 2
    assert by_route["tencent:seedream-image-v5.0-flash"].price["per_image"] == 0.12
    assert by_route["tencent:minimax-video-h3-lite"].price["480p"] == 0.16
    assert by_route["tencent:minimax-speech-2.8-turbo"].price["per_10k_characters"] == 2
    assert by_route["tencent:hy-asr-3.0"].price["per_second"] == 0.00022
    assert by_route["tencent:mureka-music-v9"].price["lyrics"] == 0.33
    assert by_route["tencent:kinfra-text-embedding-0.6b"].capabilities.dimensions == [1024]
    assert by_route["tencent:kinfra-vl-embedding-2b"].capabilities.dimensions == [2048]


def test_original_vendor_models_remain_active_alongside_tokenhub(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    by_route = {entry.route_key: entry for entry in registry.models}
    for route_key in (
        "deepseek:deepseek-flash",
        "volcengine:doubao-seedance-2-5-260628",
        "qwen:qwen3.7-text-embedding-flash",
        "minimax:minimax-video-h3-lite",
        "kling:kling-video-v4-flash",
        "zhipu:glm-5.3-flash",
        "tencent:wand-asr-v1",
        "tencent:hy-image-v3.5-preview",
    ):
        assert by_route[route_key].status == "active", route_key
    assert by_route["minimax:minimax-video-h3-lite"].provider == "minimax"
    assert "volcengine:doubao-seed-1-6" not in by_route
    assert "seed-ark:doubao-seed-audio-1-5-261128" not in by_route
    assert by_route["tencent:minimax-video-h3-lite"].provider == "tencent"

def test_all_active_models_have_english_parameter_definitions(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    active = [entry for entry in registry.models if entry.status == "active"]
    assert len(active) == 37
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for entry in active:
        assert entry.capability_definitions, entry.route_key
        for definition in entry.capability_definitions:
            assert definition.parameters, entry.route_key
            assert definition.bindings, entry.route_key
            dumped = definition.model_dump(by_alias=True)
            assert not cjk.search(json.dumps(dumped, ensure_ascii=False)), entry.route_key
