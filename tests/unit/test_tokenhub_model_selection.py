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
    "deepseek": 11, "vidu": 8, "moonshot": 8, "zhipu": 5, "pixverse": 5,
    "kinfra": 4, "tenlai": 3, "miora": 3, "seedream": 3, "stepfun": 2,
    "mureka": 2, "hidream": 2, "hi3d": 2, "xiaomi-mimo": 2, "index": 1,
    "rodin": 1, "youtu": 1, "qwen": 4,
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


def test_all_tokenhub_models_are_loaded_and_grouped_by_vendor(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    tokenhub = [entry for entry in registry.models if entry.provider == "tencent"]
    assert len(tokenhub) == 176
    assert len({entry.route_key for entry in tokenhub}) == 176
    assert all(entry.route_key == f"tencent:{entry.model_name}" for entry in tokenhub)
    assert Counter(entry.vendor for entry in tokenhub) == Counter(EXPECTED_BRANDS)
    assert Counter(entry.status for entry in tokenhub) == Counter({"active": 161, "disabled": 15})
    vendor_files = sorted((ROOT / "configs" / "models").glob("registry.tokenhub.*.json"))
    assert len(vendor_files) == 23
    assert not (ROOT / "configs" / "models" / "registry.tencent.json").exists()
    assert all(entry.capability_definitions for entry in tokenhub)
    assert all(d.parameters for entry in tokenhub for d in entry.capability_definitions)
    assert all(d.bindings for entry in tokenhub for d in entry.capability_definitions)
    api_models = sum(
        1 for entry in tokenhub
        if any(d.bindings[0].capability.get("tokenhubApi") for d in entry.capability_definitions)
    )
    assert api_models == 75
    assert sum(len(entry.capability_definitions) for entry in tokenhub) == 216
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


def test_tokenhub_whitelist_models_are_separated(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    whitelist = [entry for entry in registry.models if entry.route_key.startswith("tencent:custom-model-")]
    assert {entry.model_name for entry in whitelist} == {
        "custom-model-happywan",
        "custom-model-happywan-prime",
        "custom-model-wan-v3.0",
        "custom-model-wan-v3.0-prime",
    }
    for entry in whitelist:
        assert entry.provider == "tencent"
        assert entry.vendor == "qwen"
        assert entry.task == "video_generation"
        assert entry.modality == "video"
        assert entry.status == "active"
        assert entry.harness_product == "tokenhub.video"
        assert entry.upstream.base_url == "https://tokenhub.tencentmaas.com/v1"
        assert entry.capability_definitions
        blind = entry.capability_definitions[0].bindings[0]
        assert blind.protocol == "openai-compatible-text"
        assert blind.api_suffix == "/chat/completions"
        assert "tokenhubWhitelist" in blind.capability
        assert entry.price["charging"]
        assert entry.tokenhub_whitelist["ApiEndpoint"].endswith("/v1/chat/completions")
        assert entry.tokenhub_whitelist_group in {"wan", "happywan"}
    payload = json.loads((ROOT / "configs" / "models" / "registry.tokenhub.custom-model.json").read_text())
    assert payload["whitelist"] is True
    assert set(payload["whitelist_model_ids"]) == {entry.model_name for entry in whitelist}


def test_no_non_tokenhub_models_remain(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    assert len(registry.models) == 176
    assert {entry.provider for entry in registry.models} == {"tencent"}
    by_route = {entry.route_key: entry for entry in registry.models}
    for old_route in (
        "volcengine:doubao-seedance-2-5-260628",
        "deepseek:deepseek-flash",
        "qwen:qwen3.7-text-embedding-flash",
        "minimax:minimax-video-h3-lite",
        "kling:kling-video-v4-flash",
        "zhipu:glm-5.3-flash",
    ):
        assert old_route not in by_route
    files = sorted(path.name for path in (ROOT / "configs" / "models").glob("registry*.json"))
    assert len(files) == 23
    assert all(name.startswith("registry.tokenhub.") for name in files)

def test_all_active_models_have_english_parameter_definitions(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    active = [entry for entry in registry.models if entry.status == "active"]
    assert len(active) == 161
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for entry in active:
        assert entry.capability_definitions, entry.route_key
        for definition in entry.capability_definitions:
            assert definition.parameters, entry.route_key
            assert definition.bindings, entry.route_key
            dumped = definition.model_dump(by_alias=True)
            assert not cjk.search(json.dumps(dumped, ensure_ascii=False)), entry.route_key


def test_kimi_k3_2_flash_registry_entry(tmp_path: Path) -> None:
    registry = load_model_registry(_settings(tmp_path))
    entry = next(item for item in registry.models if item.route_key == "tencent:kimi-k3.2-flash")
    assert entry.provider == "tencent"
    assert entry.vendor == "moonshot"
    assert entry.model_name == "kimi-k3.2-flash"
    assert entry.display_name == "Kimi K3.2 Flash"
    assert entry.modality == "text"
    assert entry.task == "chat"
    assert entry.availability == "on_demand"
    assert entry.status == "active"
    assert entry.region == "cn-guangzhou"
    assert entry.version == "v1"
    assert entry.harness_product == "tokenhub.text"
    assert entry.upstream is not None
    assert entry.upstream.base_url == "https://tokenhub.tencentmaas.com/v1"
    assert entry.upstream.api_key_env == "TENCENT_API_KEY"
    assert entry.capabilities.context_length == 1048000
    assert entry.capabilities.max_input_tokens == 1048000
    assert entry.capabilities.max_output_tokens == 1048000
    assert entry.capabilities.input_modalities == ["text", "image", "video"]
    assert entry.capabilities.output_modalities == ["text"]
    assert entry.capabilities.supports_thinking is True
    assert entry.capabilities.supports_vision is True
    assert entry.capabilities.tpm == 10000000
    assert entry.capabilities.qpm == 600
    assert entry.rate_limit == {"tpm": 10000000, "qpm": 600}
    assert entry.price["currency"] == "CNY"
    items = {
        item["price_name"]: item["price"]
        for charging in entry.price["charging"]
        for item in charging["items"]
    }
    assert items["Input"] == "2"
    assert items["Output"] == "8"
    assert items["Cache"] == "0.04"
    assert items["WriteCache5Min"] == "2"
    assert items["WriteCache1Hour"] == "4"
    assert entry.capability_definitions
    definition = entry.capability_definitions[0]
    assert definition.code == "chat"
    assert definition.generate_mode == "chat"
    assert definition.enabled is True
    assert definition.default_capability is True
    assert definition.evidence_status == "DECLARED"
    prompt = next(param for param in definition.parameters if param["name"] == "prompt")
    assert prompt["required"] is True
    binding = definition.bindings[0]
    assert binding.protocol == "openai-compatible-text"
    assert binding.upstream_model == "kimi-k3.2-flash"
    assert binding.api_suffix == "/chat/completions"
    assert binding.api_version == "v1"
    assert binding.default_binding is True
    assert binding.enabled is True
