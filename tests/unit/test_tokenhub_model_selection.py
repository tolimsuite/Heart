from __future__ import annotations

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


def test_cheapest_tokenhub_models_are_registered_with_official_pricing(tmp_path: Path) -> None:
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    registry = load_model_registry(settings)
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


def test_tokenhub_selection_replaces_duplicate_minimax_h3_lite_route(tmp_path: Path) -> None:
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    registry = load_model_registry(settings)
    matches = [entry for entry in registry.models if entry.model_name == "minimax-video-h3-lite"]
    assert len(matches) == 1
    assert matches[0].route_key == "tencent:minimax-video-h3-lite"

def test_only_tokenhub_and_documented_exceptions_remain_active(tmp_path: Path) -> None:
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    registry = load_model_registry(settings)
    active = [entry for entry in registry.models if entry.status == "active"]
    non_tokenhub = {entry.route_key for entry in active if entry.provider != "tencent"}
    assert non_tokenhub == {
        "volcengine:doubao-seedance-2-5-260628",
        "volcengine:doubao-seedance-2-5-flash-261115",
        "volcengine:doubao-seedance-2-0-260128",
        "volcengine:doubao-seedance-2-0-fast-260128",
        "volcengine:doubao-seedance-2-0-mini-260615",
        "qwen:qwen3.7-text-rerank",
    }
