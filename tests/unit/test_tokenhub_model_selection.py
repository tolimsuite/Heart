from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from app.core.config.settings import Settings
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_BRANDS = {
    "hunyuan": 42, "minimax": 22, "kling": 17, "wand": 16, "tripo": 12,
    "deepseek": 11, "vidu": 8, "moonshot": 7, "zhipu": 5, "pixverse": 5,
    "kinfra": 4, "tenlai": 3, "miora": 3, "seedream": 3, "stepfun": 2,
    "mureka": 2, "hidream": 2, "hi3d": 2, "xiaomi-mimo": 2, "index": 1,
    "rodin": 1, "youtu": 1,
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


def test_all_171_tokenhub_models_are_loaded_and_grouped_by_vendor(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    tokenhub = [entry for entry in registry.models if entry.provider == "tencent"]
    assert len(tokenhub) == 171
    assert len({entry.route_key for entry in tokenhub}) == 171
    assert all(entry.route_key == f"tencent:{entry.model_name}" for entry in tokenhub)
    assert Counter(entry.vendor for entry in tokenhub) == Counter(EXPECTED_BRANDS)
    assert Counter(entry.status for entry in tokenhub) == Counter({"active": 156, "disabled": 15})
    vendor_files = sorted((ROOT / "configs" / "models").glob("registry.tokenhub.*.json"))
    assert len(vendor_files) == 22
    assert not (ROOT / "configs" / "models" / "registry.tencent.json").exists()
    assert all(entry.capability_definitions for entry in tokenhub)
    assert all(d.parameters for entry in tokenhub for d in entry.capability_definitions)
    assert all(d.bindings for entry in tokenhub for d in entry.capability_definitions)
    api_models = sum(
        1 for entry in tokenhub
        if any(d.bindings[0].capability.get("tokenhubApi") for d in entry.capability_definitions)
    )
    assert api_models == 71
    assert sum(len(entry.capability_definitions) for entry in tokenhub) == 205
    by_route = {entry.route_key: entry for entry in tokenhub}
    hy4 = by_route["tencent:hy4-flash"]
    assert hy4.vendor == "hunyuan"
    assert hy4.task == "chat"
    assert hy4.capabilities.context_length == 1024000
    assert hy4.price["currency"] == "CNY"
    assert hy4.price["charging"]
    assert by_route["tencent:hy-image-v3.5-preview"].vendor == "hunyuan"
    assert by_route["tencent:wand-asr-v1"].vendor == "wand"
    assert by_route["tencent:hy3"].status == "disabled"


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
    assert by_route["tencent:minimax-video-h3-lite"].provider == "tencent"
    assert "volcengine:doubao-seed-1-6" not in by_route
    assert "seed-ark:doubao-seed-audio-1-5-261128" not in by_route


def test_all_active_models_have_english_parameter_definitions(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    active = [entry for entry in registry.models if entry.status == "active"]
    assert len(active) == 182
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for entry in active:
        assert entry.capability_definitions, entry.route_key
        for definition in entry.capability_definitions:
            assert definition.parameters, entry.route_key
            assert definition.bindings, entry.route_key
            dumped = definition.model_dump(by_alias=True)
            assert not cjk.search(json.dumps(dumped, ensure_ascii=False)), entry.route_key
