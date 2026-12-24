from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.base import ProviderFailure
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter

ROOT = Path(__file__).resolve().parents[2]

REF_A = "https://example.test/ref-a.png"
REF_B = "https://example.test/ref-b.png"
VIDEO = "https://example.test/ref.mp4"
AUDIO = "https://example.test/ref.mp3"
AUDIO_WAV = "https://example.test/ref.wav"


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


def _submit(registry, entry, capability_code, prompt, *, parameters, params=None):
    definition = next(item for item in entry.capability_definitions if item.code == capability_code)
    binding = next(item for item in definition.bindings if item.enabled and item.default_binding)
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
            "defer_polling": True,
        },
    )
    captured: list[tuple[str, dict[str, Any]]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        captured.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"task_id": "task_mock", "id": "task_mock", "status": "queued"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
        adapter.invoke(request)
    assert captured, "expected a vendor POST"
    return captured[0]


def test_pixverse_v7_named_references_preserve_ref_name_without_unsupported_image_type(registry):
    entry = _entry(registry, "pixverse-video-v7")
    prompt = "@dog runs at @motion with @sound"
    path, body = _submit(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        prompt,
        parameters={
            "prompt": prompt,
            "duration": 5,
            "quality": "720p",
            "aspect_ratio": "16:9",
            "image_references": [{"img_id": REF_A, "ref_name": "dog", "type": "subject"}],
            "video_references": [{"video_url": VIDEO, "ref_name": "motion"}],
            "audio_references": [{"audio_url": AUDIO, "ref_name": "sound"}],
        },
    )
    assert path == "/v1/wand/pixverse/reference-to-video"
    assert body["prompt"] == prompt
    assert body["image_references"] == [{"img_id": REF_A, "ref_name": "dog"}]
    assert body["video_references"] == [{"video_url": VIDEO, "ref_name": "motion"}]
    assert body["audio_references"] == [{"audio_url": AUDIO, "ref_name": "sound"}]
    assert body["duration"] == 5
    assert body["quality"] == "720p"


def test_pixverse_v7_plain_reference_arrays_keep_legacy_entry_shapes(registry):
    entry = _entry(registry, "pixverse-video-v7")
    path, body = _submit(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        "@dog plays at @room",
        parameters={
            "prompt": "@dog plays at @room",
            "duration": 5,
            "quality": "720p",
            "options": {
                "referenceImages": [REF_A, REF_B],
                "referenceVideos": [VIDEO],
                "referenceAudios": [AUDIO],
            },
        },
    )
    assert path == "/v1/wand/pixverse/reference-to-video"
    assert body["image_references"] == [{"img_id": REF_A}, {"img_id": REF_B}]
    assert body["video_references"] == [{"video_url": VIDEO}]
    assert body["audio_references"] == [{"audio_url": AUDIO}]


def test_pixverse_non_v7_keeps_documented_image_reference_type(registry):
    entry = _entry(registry, "pixverse-video-v6.0")
    _path, body = _submit(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        "@dog",
        parameters={
            "prompt": "@dog",
            "duration": 5,
            "quality": "720p",
            "image_references": [{"img_id": REF_A, "ref_name": "dog", "type": "subject"}],
        },
    )
    assert body["image_references"] == [{"img_id": REF_A, "ref_name": "dog", "type": "subject"}]


def test_yt_humanactor_structured_logo_and_hidden_base64_fallback(registry):
    entry = _entry(registry, "yt-video-humanactor")
    path, body = _submit(
        registry,
        entry,
        "wand_yt_video_humanactor_generation",
        "the person waves",
        parameters={
            "prompt": "the person waves",
            "audio_url": AUDIO,
            "image_base64": "data:image/png;base64,AAAA",
            "logo_add": 0,
            "logo_param": {
                "logo_url": "https://example.test/logo.png",
                "logoRect": {"X": -222, "Y": -54, "Width": 202, "Height": 34},
            },
        },
    )
    assert path == "/v1/api/video/submit"
    assert body["image_base64"] == "data:image/png;base64,AAAA"
    assert "image_url" not in body
    assert body["logo_param"] == {
        "logo_url": "https://example.test/logo.png",
        "logo_rect": {"x": -222, "y": -54, "width": 202, "height": 34},
    }
    assert body["logo_add"] == 0


def test_yt_humanactor_prefers_image_url_over_hidden_base64(registry):
    entry = _entry(registry, "yt-video-humanactor")
    _path, body = _submit(
        registry,
        entry,
        "wand_yt_video_humanactor_generation",
        "the person waves",
        parameters={
            "prompt": "the person waves",
            "audio_url": AUDIO,
            "image_url": REF_A,
            "image_base64": "data:image/png;base64,AAAA",
        },
    )
    assert body["image_url"] == REF_A
    assert "image_base64" not in body


@pytest.mark.parametrize(
    "parameters",
    [
        {"prompt": "x"},
        {"prompt": "x", "audio_url": "https://example.test/ref.m4a"},
        {"prompt": "x", "referenceAudios": [{"sampleUrl": AUDIO, "format": "m4a"}]},
        {"prompt": "x", "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3", "durationMs": 1000}]},
        {"prompt": "x", "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3", "durationMs": 61000}]},
        {"prompt": "x", "referenceAudios": [{"sampleUrl": AUDIO, "format": "mp3", "fileSize": 10485761}]},
    ],
)
def test_yt_humanactor_audio_validation_returns_readable_bad_request(registry, parameters):
    entry = _entry(registry, "yt-video-humanactor")
    with pytest.raises(ProviderFailure) as raised:
        _submit(registry, entry, "wand_yt_video_humanactor_generation", "x", parameters=parameters)
    assert raised.value.status_code == 400
    assert raised.value.code == "provider_invalid_request"


def test_yt_humanactor_accepts_valid_reference_audio_metadata(registry):
    entry = _entry(registry, "yt-video-humanactor")
    _path, body = _submit(
        registry,
        entry,
        "wand_yt_video_humanactor_generation",
        "x",
        parameters={
            "prompt": "x",
            "image_url": REF_A,
            "referenceAudios": [
                {"sampleUrl": AUDIO_WAV, "format": "wav", "durationMs": 30000, "fileSize": 2048}
            ],
        },
    )
    assert body["audio_url"] == AUDIO_WAV


def test_vidu_structured_subjects_pass_through_without_top_level_images(registry):
    entry = _entry(registry, "vidu-video-q3-turbo")
    _path, body = _submit(
        registry,
        entry,
        "wand_vidu_reference_to_video",
        "@girl and @boy eat hotpot",
        parameters={
            "prompt": "@girl and @boy eat hotpot",
            "subjects": [
                {"name": "girl", "images": [REF_A], "voice_id": "voice-1", "caption": "drop me"},
                {"name": "boy", "videos": [VIDEO]},
            ],
            "options": {"referenceImages": [REF_B], "duration": 5},
        },
    )
    assert body["subjects"] == [
        {"name": "girl", "images": [REF_A], "voice_id": "voice-1"},
        {"name": "boy", "videos": [VIDEO]},
    ]
    assert "images" not in body
    assert "videos" not in body
    assert body["prompt"] == "@girl and @boy eat hotpot"


def test_vidu_plain_string_subjects_fall_back_to_official_images_mode(registry):
    entry = _entry(registry, "vidu-video-q3-turbo")
    _path, body = _submit(
        registry,
        entry,
        "wand_vidu_reference_to_video",
        "a cat at the beach",
        parameters={
            "prompt": "a cat at the beach",
            "subjects": [REF_A],
        },
    )
    assert body["images"] == [REF_A]
    assert "subjects" not in body


def test_vidu_start_end_sends_distinct_first_and_last_frames_in_official_images_array(registry):
    entry = _entry(registry, "vidu-video-q3-pro")
    path, body = _submit(
        registry,
        entry,
        "wand_vidu_start_end_to_video",
        "two distinct frames",
        parameters={
            "prompt": "two distinct frames",
            "imageUrl": REF_A,
            "options": {"lastFrameImageUrl": REF_B, "duration": 5, "resolution": "540p"},
        },
    )
    assert path == "/v1/wand/vidu/start-end-to-video"
    assert body["images"] == [REF_A, REF_B]
    assert body["duration"] == 5
    assert body["resolution"] == "540p"


def test_kling_mixed_vendor_options_are_extracted_by_official_whitelist(registry):
    entry = _entry(registry, "kling-video-v4")
    _path, body = _submit(
        registry,
        entry,
        "wand_kling_text_to_video",
        "A cat",
        parameters={
            "prompt": "A cat",
            "options": {
                "settings": {"resolution": "720p"},
                "referenceImages": [REF_A],
                "options": {
                    "external_task_id": "ext-1",
                    "watermark_info": {"enabled": False},
                },
            },
        },
    )
    assert body["options"] == {
        "external_task_id": "ext-1",
        "watermark_info": {"enabled": False},
    }
    assert body["settings"] == {"resolution": "720p"}
    assert "referenceImages" not in body


def test_kling_unknown_vendor_option_is_rejected_not_silently_dropped(registry):
    entry = _entry(registry, "kling-video-v4")
    with pytest.raises(ProviderFailure) as raised:
        _submit(
            registry,
            entry,
            "wand_kling_text_to_video",
            "A cat",
            parameters={
                "prompt": "A cat",
                "options": {
                    "settings": {"resolution": "720p"},
                    "options": {"callback_url": "https://example.test/cb"},
                },
            },
        )
    assert raised.value.status_code == 400
    assert raised.value.code == "provider_invalid_request"
    assert "callback_url" in str(raised.value)
