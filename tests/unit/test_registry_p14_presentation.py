from __future__ import annotations

from pathlib import Path

from app.core.config.settings import Settings
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]


def _registry(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    settings = Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    return load_model_registry(settings)


def test_active_image_capability_codes_are_preserved_for_right_hand_localization(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    image_caps = [
        (entry.model_name, definition)
        for entry in registry.models
        if entry.modality == "image" and entry.status == "active"
        for definition in entry.capability_definitions
        if definition.enabled
    ]
    assert len(image_caps) == 22
    # Heart keeps the provider route label in English; RightHand presents localized names.
    assert all(definition.label.startswith("Image API:") for _, definition in image_caps)
    assert {
        (entry.model_name, definition.code, definition.generate_mode)
        for entry in registry.models
        if entry.modality == "image" and entry.status == "active"
        for definition in entry.capability_definitions
        if definition.enabled
    } >= {
        ("hy-image-v3.5", "wand_hunyuan_image_generation_text_to_image", "text_to_image"),
        ("hy-image-v3.5", "wand_hunyuan_image_generation_image_to_image", "image_to_image"),
    }


def test_yt_humanactor_schema_structures_logo_param_without_wire_rename(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    entry = next(item for item in registry.models if item.model_name == "yt-video-humanactor")
    definition = entry.capability_definitions[0]
    params = {item["name"]: item for item in definition.parameters}
    assert set(params) == {
        "prompt", "audio_url", "image_url", "image_base64", "resolution",
        "frame_rate", "logo_add", "logo_param",
    }
    logo = params["logo_param"]
    assert logo.get("widget") != "hidden"
    props = {item["name"]: item for item in logo["properties"]}
    assert set(props) == {"logo_url", "logo_image", "logo_rect"}
    assert "widget" not in props["logo_url"]
    assert props["logo_image"]["widget"] == "hidden"
    rect = {item["name"]: item for item in props["logo_rect"]["properties"]}
    assert set(rect) == {"x", "y", "width", "height"}
    assert all(item["type"] == "integer" and not item["required"] for item in rect.values())
    assert params["image_base64"]["widget"] == "hidden"
    binding = definition.bindings[0]
    assert binding.api_suffix == "/api/video/submit"
    assert binding.task_query_suffix == "/api/video/query"


def test_p13_capability_codes_are_preserved_after_label_and_schema_cleanup(tmp_path, monkeypatch):
    registry = _registry(tmp_path, monkeypatch)
    by_model = {entry.model_name: entry for entry in registry.models}
    assert [item.code for item in by_model["hy-image-v3.5"].capability_definitions] == [
        "wand_hunyuan_image_generation_text_to_image",
        "wand_hunyuan_image_generation_image_to_image",
    ]
    assert [item.code for item in by_model["pixverse-video-v7"].capability_definitions] == [
        "wand_pixverse_text_to_video",
        "wand_pixverse_image_to_video",
        "wand_pixverse_reference_to_video",
    ]
    assert [item.code for item in by_model["wand-vega-video-1.0-rtc"].capability_definitions] == [
        "wand_vega_video_rtc_text_to_video",
        "wand_vega_video_rtc_image_to_video",
        "wand_vega_video_rtc_first_last_frame_to_video",
        "wand_vega_video_rtc_reference_to_video",
    ]
    assert [item.code for item in by_model["yt-video-humanactor"].capability_definitions] == [
        "wand_yt_video_humanactor_generation",
    ]
