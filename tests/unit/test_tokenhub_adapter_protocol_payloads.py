from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter, _SUCCESS_STATUSES

ROOT = Path(__file__).resolve().parents[2]

REF_A = "https://example.test/reference-a.png"
REF_B = "https://example.test/reference-b.png"
FIRST = "https://example.test/first.png"
LAST = "https://example.test/last.png"
VIDEO = "https://example.test/reference.mp4"
AUDIO = "https://example.test/reference.mp3"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    return load_model_registry(_settings(tmp_path))


def _entry(registry, name: str):
    return next(entry for entry in registry.models if entry.model_name == name)


class _Capture:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.paths: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        if request.method == "POST":
            self.bodies.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "task_id": "task_mock",
                    "id": "task_mock",
                    "status": "succeeded",
                    "data": [{"url": "https://example.test/result.png"}],
                    "video_url": "https://example.test/result.mp4",
                },
            )
        return httpx.Response(
            200,
            json={
                "task_id": "task_mock",
                "id": "task_mock",
                "status": "succeeded",
                "video_url": "https://example.test/result.mp4",
            },
        )


def _invoke(registry, entry, capability_code, prompt, *, parameters, params=None):
    definition = next(
        item for item in entry.capability_definitions if item.code == capability_code
    )
    binding = next(
        item for item in definition.bindings if item.enabled and item.default_binding
    )
    request = ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="tencent",
        model=entry.model_name,
        prompt=prompt,
        params=params or {},
        metadata={
            "capability_code": definition.code,
            "binding_code": binding.code,
            "capability_parameters": parameters,
            "orchestration_options": {
                "right_hand_protocol": binding.protocol,
                "right_hand_api_suffix": binding.api_suffix,
            },
        },
    )
    capture = _Capture()
    with httpx.Client(transport=httpx.MockTransport(capture.handle)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        adapter.invoke(request)
    assert capture.bodies, "expected a POST to the vendor endpoint"
    return capture.bodies[0], capture.paths


def test_hy_image_preview_builds_multimodal_messages_from_reference_images(registry):
    entry = _entry(registry, "hy-image-v3.5-preview")
    prompt = "把两张参考图合成一张海边日落图"
    body, paths = _invoke(
        registry,
        entry,
        "wand_hunyuan_image_v35_generation",
        prompt,
        parameters={
            "modelName": entry.model_name,
            "prompt": prompt,
            "size": "1024x1024",
            "options": {"referenceImages": [REF_A, REF_B], "seed": 17},
        },
    )
    assert paths[0] == "/v1/wand/hunyuan-image/v35-generation"
    assert body["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": REF_A}},
                {"type": "image_url", "image_url": {"url": REF_B}},
            ],
        }
    ]
    assert body["size"] == "1024x1024"
    assert body["seed"] == 17
    assert "task_type" not in body


def test_hy_image_preview_plain_text_message_still_works(registry):
    entry = _entry(registry, "hy-image-v3.5-preview")
    body, _ = _invoke(
        registry,
        entry,
        "wand_hunyuan_image_v35_generation",
        "draw a cat",
        parameters={"prompt": "draw a cat"},
    )
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "draw a cat"}]}
    ]


@pytest.mark.parametrize(
    "model_name",
    [
        "wand-vega-image-lite",
        "wand-vega-image-flash",
        "wand-vega-image-pro",
        "wand-vega-image-1.5-pro",
    ],
)
def test_wand_image_builds_input_from_reference_images_and_passes_output_options(
    registry, model_name
):
    entry = _entry(registry, model_name)
    body, _ = _invoke(
        registry,
        entry,
        "wand_vega_images_generations",
        "a butterfly painting",
        parameters={
            "prompt": "a butterfly painting",
            "size": "1024x1024",
            "options": {
                "referenceImages": [REF_A, REF_B],
                "output_format": "webp",
                "output_compression": 87,
                "extra": {"sync": True},
            },
        },
    )
    assert body["prompt"] == "a butterfly painting"
    assert body["size"] == "1024x1024"
    assert body["input"] == [
        {
            "content": [
                {"type": "input_image", "image_url": REF_A},
                {"type": "input_image", "image_url": REF_B},
            ]
        }
    ]
    assert body["output_format"] == "webp"
    assert body["output_compression"] == 87
    assert body["extra"] == {"sync": True}


def test_kling_text_to_video_passes_nested_settings_unchanged(registry):
    entry = _entry(registry, "kling-video-v4")
    settings = {
        "resolution": "1080p",
        "aspect_ratio": "21:9",
        "duration": 12,
        "dynamic_range": "hdr",
        "multi_shot": True,
        "audio": "native",
    }
    body, paths = _invoke(
        registry,
        entry,
        "wand_kling_text_to_video",
        "A cat on a train",
        parameters={
            "prompt": "A cat on a train",
            "durationSeconds": 12,
            "aspectRatio": "21:9",
            "audio": True,
            "options": {
                "prompt": "A cat on a train",
                "settings": settings,
                "referenceImages": [REF_A],
            },
        },
    )
    assert paths[0] == "/v1/wand/kling/text-to-video"
    assert body["settings"] == settings
    assert body["prompt"] == "A cat on a train"
    assert "options" not in body
    assert "referenceImages" not in body


def test_kling_text_to_video_keeps_explicit_vendor_options_only(registry):
    entry = _entry(registry, "kling-video-v4")
    body, _ = _invoke(
        registry,
        entry,
        "wand_kling_text_to_video",
        "A cat",
        parameters={
            "options": {
                "settings": {"resolution": "720p"},
                "referenceImages": [REF_A],
                "options": {"watermark_info": {"enabled": False}},
            }
        },
    )
    assert body["options"] == {"watermark_info": {"enabled": False}}
    assert body["settings"] == {"resolution": "720p"}


def test_kling_image_to_video_builds_contents_from_reference_frame_images(registry):
    entry = _entry(registry, "kling-video-v4")
    settings = {"resolution": "1080p", "duration": 5}
    body, _ = _invoke(
        registry,
        entry,
        "wand_kling_image_to_video",
        "让画面中的猫缓慢转头",
        parameters={
            "prompt": "让画面中的猫缓慢转头",
            "options": {"referenceImages": [FIRST, LAST], "settings": settings},
        },
    )
    assert body["contents"] == [
        {"type": "prompt", "text": "让画面中的猫缓慢转头"},
        {"type": "first_frame", "url": FIRST},
        {"type": "last_frame", "url": LAST},
    ]
    assert body["settings"] == settings


def test_kling_image_v4_builds_reference_image_contents_and_settings(registry):
    entry = _entry(registry, "kling-image-v4")
    settings = {
        "result_type": "series",
        "series_amount": 4,
        "resolution": "2k",
        "aspect_ratio": "3:4",
    }
    body, paths = _invoke(
        registry,
        entry,
        "wand_kling_image_image_generation",
        "用两张参考图生成组图",
        parameters={
            "prompt": "用两张参考图生成组图",
            "options": {
                "referenceImages": [REF_A, REF_B],
                "settings": settings,
                "options": {"watermark_info": {"enabled": False}},
            },
        },
    )
    assert paths[0] == "/v1/wand/kling-image/image-generation"
    assert body["contents"] == [
        {"type": "prompt", "text": "用两张参考图生成组图"},
        {"type": "refer_image", "url": REF_A},
        {"type": "refer_image", "url": REF_B},
    ]
    assert body["settings"] == settings
    assert body["options"] == {"watermark_info": {"enabled": False}}


def test_kling_omni_video_builds_frames_reference_images_and_feature_video(registry):
    entry = _entry(registry, "kling-video-v4")
    settings = {"resolution": "1080p", "duration": 5, "audio": "native"}
    body, _ = _invoke(
        registry,
        entry,
        "wand_kling_omni_video",
        "参考 @image_1 的服装与 @video_1 的节奏",
        parameters={
            "prompt": "参考 @image_1 的服装与 @video_1 的节奏",
            "imageUrl": FIRST,
            "options": {
                "lastFrameImageUrl": LAST,
                "referenceImages": [REF_A],
                "referenceVideos": [VIDEO],
                "settings": settings,
            },
        },
    )
    assert body["contents"] == [
        {"type": "prompt", "text": "参考 @image_1 的服装与 @video_1 的节奏"},
        {"type": "first_frame", "url": FIRST},
        {"type": "last_frame", "url": LAST},
        {"type": "refer_image", "url": REF_A},
        {"type": "feature_video", "url": VIDEO},
    ]
    assert body["settings"] == settings


def test_kling_motion_control_builds_image_and_video_contents(registry):
    entry = _entry(registry, "kling-video-motion-control-v3.0")
    settings = {"character_orientation": "video", "resolution": "1080p"}
    body, _ = _invoke(
        registry,
        entry,
        "wand_kling_motion_control",
        "让参考人物复刻动作",
        parameters={
            "prompt": "让参考人物复刻动作",
            "imageUrl": FIRST,
            "options": {"referenceVideos": [VIDEO], "settings": settings},
        },
    )
    assert body["contents"] == [
        {"type": "prompt", "text": "让参考人物复刻动作"},
        {"type": "image", "url": FIRST},
        {"type": "video", "url": VIDEO},
    ]
    assert body["settings"] == settings


def test_minimax_h3_content_contains_prompt_and_reference_images(registry):
    entry = _entry(registry, "minimax-video-h3-lite")
    body, _ = _invoke(
        registry,
        entry,
        "wand_minimax_video_v2_generation",
        "A cat walking through rain",
        parameters={
            "prompt": "A cat walking through rain",
            "durationSeconds": 6,
            "aspectRatio": "16:9",
            "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3"}],
            "options": {
                "referenceImages": [REF_A, REF_B],
                "referenceVideos": [VIDEO],
                "resolution": "768P",
            },
        },
    )
    assert body["content"] == [
        {"type": "text", "text": "A cat walking through rain"},
        {"type": "image_url", "image_url": {"url": REF_A}, "role": "reference_image"},
        {"type": "image_url", "image_url": {"url": REF_B}, "role": "reference_image"},
        {"type": "video_url", "video_url": {"url": VIDEO}, "role": "reference_video"},
        {"type": "audio_url", "audio_url": {"url": AUDIO}, "role": "reference_audio"},
    ]
    assert body["resolution"] == "768P"
    assert body["duration"] == 6
    assert body["ratio"] == "16:9"


def test_minimax_h3_content_keeps_first_and_last_frame_roles(registry):
    entry = _entry(registry, "minimax-video-h3-lite")
    body, _ = _invoke(
        registry,
        entry,
        "wand_minimax_video_v2_generation",
        "A cat walking through rain",
        parameters={
            "prompt": "A cat walking through rain",
            "imageUrl": FIRST,
            "durationSeconds": 6,
            "aspectRatio": "16:9",
            "options": {"lastFrameImageUrl": LAST, "resolution": "768P"},
        },
    )
    assert body["content"] == [
        {"type": "text", "text": "A cat walking through rain"},
        {"type": "image_url", "image_url": {"url": FIRST}, "role": "first_frame"},
        {"type": "image_url", "image_url": {"url": LAST}, "role": "last_frame"},
    ]


def test_wand_vega_video_1_0_lite_builds_content_with_roles(registry):
    entry = _entry(registry, "wand-vega-video-1.0-lite")
    body, paths = _invoke(
        registry,
        entry,
        "wand_vega_videos_tasks",
        "A cat walking through rain",
        parameters={
            "prompt": "A cat walking through rain",
            "durationSeconds": 8,
            "aspectRatio": "9:16",
            "options": {
                "referenceImages": [REF_A],
                "referenceVideos": [VIDEO],
                "resolution": "1080P",
            },
        },
    )
    assert paths[0] == "/v1/wand/vega-videos/tasks"
    assert body["content"] == [
        {"type": "text", "text": "A cat walking through rain"},
        {"type": "image_url", "image_url": {"url": REF_A}, "role": "reference_image"},
        {"type": "video_url", "video_url": {"url": VIDEO}, "role": "reference_video"},
    ]
    assert body["resolution"] == "1080P"
    assert body["duration"] == 8
    assert body["ratio"] == "9:16"
    assert "options" not in body


def test_wand_previs_contents_use_string_image_url(registry):
    entry = _entry(registry, "wand-vega-previs-1.0-lite")
    settings = {"aspect_ratio": "16:9", "previous_task_id": "task_previous"}
    body, _ = _invoke(
        registry,
        entry,
        "wand_videos_previs",
        "一个机器人在雨夜街头慢慢走向镜头",
        parameters={
            "prompt": "一个机器人在雨夜街头慢慢走向镜头",
            "options": {"referenceImages": [REF_A], "settings": settings},
        },
    )
    assert body["contents"] == [
        {"type": "text", "text": "一个机器人在雨夜街头慢慢走向镜头"},
        {"type": "image_url", "url": REF_A},
    ]
    assert body["settings"] == settings


def test_pixverse_reference_to_video_maps_reference_images_to_image_references(registry):
    entry = _entry(registry, "pixverse-video-v6.0")
    body, _ = _invoke(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        "@dog plays at @room",
        parameters={
            "prompt": "@dog plays at @room",
            "options": {
                "referenceImages": [REF_A, REF_B],
                "duration": 5,
                "quality": "720p",
            },
        },
    )
    assert body["image_references"] == [
        {"img_id": REF_A},
        {"img_id": REF_B},
    ]
    assert body["duration"] == 5
    assert body["quality"] == "720p"


def test_vidu_reference_to_video_maps_images_and_videos(registry):
    entry = _entry(registry, "vidu-video-q3-turbo")
    body, _ = _invoke(
        registry,
        entry,
        "wand_vidu_reference_to_video",
        "a cat at the beach",
        parameters={
            "prompt": "a cat at the beach",
            "options": {
                "referenceImages": [REF_A],
                "referenceVideos": [VIDEO],
                "duration": 5,
                "resolution": "720p",
            },
        },
        params={"audio": {"enabled": True}},
    )
    assert body["images"] == [REF_A]
    assert body["videos"] == [VIDEO]
    assert body["audio"] is True
    assert body["duration"] == 5


def test_wand_image_registry_declares_documented_output_fields(registry):
    model_names = [
        "wand-vega-image-lite",
        "wand-vega-image-flash",
        "wand-vega-image-pro",
        "wand-vega-image-1.5-pro",
    ]
    for model_name in model_names:
        entry = _entry(registry, model_name)
        definition = entry.capability_definitions[0]
        parameters = {item["name"]: item for item in definition.parameters}
        assert parameters["output_format"]["choices"] == ["png", "jpeg", "webp", "avif"]
        assert parameters["output_compression"]["minimum"] == 0
        assert parameters["output_compression"]["maximum"] == 100
        extra_properties = parameters["extra"]["properties"]
        assert isinstance(extra_properties, list)
        sync = next(item for item in extra_properties if item["name"] == "sync")
        assert sync["type"] == "boolean"
        binding = definition.bindings[0]
        assert {mapping.target for mapping in binding.mappings} == set(parameters)


def test_every_official_tokenhub_binding_maps_every_declared_parameter(registry):
    checked = 0
    for entry in registry.models:
        for definition in entry.capability_definitions:
            for binding in definition.bindings:
                if not (binding.capability or {}).get("tokenhubApi"):
                    continue
                checked += 1
                parameter_names = {
                    str(parameter.get("name")) for parameter in definition.parameters
                }
                mapped = {mapping.target for mapping in binding.mappings}
                missing = parameter_names - mapped
                assert not missing, (
                    entry.model_name,
                    definition.code,
                    binding.code,
                    sorted(missing),
                )
    assert checked > 0


def test_official_kling_succeed_status_is_terminal_success():
    # Official TokenHub Kling image guide uses task_status=succeed (not succeeded).
    # https://cloud.tencent.com/document/product/1823/138803 (updated 2026-12-01)
    assert "succeed" in _SUCCESS_STATUSES
