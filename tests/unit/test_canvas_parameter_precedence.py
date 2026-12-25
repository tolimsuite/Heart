from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter

ROOT = Path(__file__).resolve().parents[2]
REF_A = "https://example.test/reference-a.png"
REF_B = "https://example.test/reference-b.png"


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


def _invoke(
    registry,
    entry,
    capability_code: str,
    prompt: str,
    *,
    parameters: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    definition = next(
        item for item in entry.capability_definitions if item.code == capability_code
    )
    binding = next(
        item for item in definition.bindings if item.enabled and item.default_binding
    )
    request = ProviderRequest(
        task_id="task_precedence",
        trace_id="trace_precedence",
        provider="tencent",
        model=entry.model_name,
        prompt=prompt,
        params=params,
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
    bodies: list[dict[str, Any]] = []

    def handle(http_request: httpx.Request) -> httpx.Response:
        if http_request.method == "POST":
            bodies.append(json.loads(http_request.content))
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

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        ).invoke(request)
    assert bodies, "expected a POST to the vendor endpoint"
    return bodies[0]


def test_kling_image_explicit_aspect_ratio_and_resolution_outrank_prompt_defaults(
    registry,
):
    entry = _entry(registry, "kling-image-v3")
    prompt = "A calm mountain lake at dawn."
    body = _invoke(
        registry,
        entry,
        "wand_kling_image_generation",
        prompt,
        parameters={
            "modelName": "kling-image-v3",
            "capabilityCode": "wand_kling_image_generation",
            "prompt": prompt,
            "negativePrompt": "不要文字，不要水印",
            "options": {"aspectRatio": "1:1", "resolution": "2k", "n": 1},
        },
        # These are the prompt-parser defaults a 16:9 harness render emits
        # before the explicit RightHand capability parameters are applied.
        params={
            "aspect_ratio": "16:9",
            "resolution": "1k",
            "size": "1k",
            "negative_constraints": ["违和感"],
        },
    )
    assert body["prompt"] == prompt
    assert body["aspect_ratio"] == "1:1"
    assert body["resolution"] == "2k"
    assert body["n"] == 1
    assert body["negative_prompt"] == "不要文字，不要水印"


def test_pixverse_text_to_video_keeps_explicit_aspect_duration_quality_audio(
    registry,
):
    entry = _entry(registry, "pixverse-video-v5.6")
    prompt = "A red fox crosses a snowy pine forest."
    body = _invoke(
        registry,
        entry,
        "wand_pixverse_text_to_video",
        prompt,
        parameters={
            "prompt": prompt,
            "durationSeconds": 8,
            "aspectRatio": "16:9",
            "audio": True,
            "options": {
                "quality": "540p",
                "generate_multi_clip_switch": False,
                "generate_audio": True,
            },
        },
        # Prompt-derived values (for example a prompt saying 5秒/9:16/无声)
        # must not displace explicit capability parameters.
        params={
            "duration_ms": 5000,
            "aspect_ratio": "9:16",
            "audio": {"enabled": False, "mode": "none"},
        },
    )
    assert body["prompt"] == prompt
    assert body["duration"] == 8
    assert body["aspect_ratio"] == "16:9"
    assert body["quality"] == "540p"
    assert body["generate_audio_switch"] is True
    assert body["generate_multi_clip_switch"] is False


@pytest.mark.parametrize(
    ("aspect", "duration", "quality", "audio"),
    [
        ("1:1", 8, "540p", True),
        ("16:9", 5, "720p", False),
    ],
)
def test_pixverse_reference_to_video_keeps_explicit_values(
    registry, aspect, duration, quality, audio
):
    entry = _entry(registry, "pixverse-video-v5.6")
    prompt = (
        "Place the character from the reference images into the night street."
    )
    references = [{"img_id": REF_A, "ref_name": "character"}, {"img_id": REF_B, "ref_name": "room"}]
    body = _invoke(
        registry,
        entry,
        "wand_pixverse_reference_to_video",
        prompt,
        parameters={
            "prompt": prompt,
            "durationSeconds": duration,
            "aspectRatio": aspect,
            "audio": audio,
            "options": {
                "quality": quality,
                "referenceImages": [REF_A, REF_B],
                "image_references": references,
                "generate_audio": audio,
            },
        },
        params={
            "duration_ms": 5000,
            "aspect_ratio": "16:9" if aspect != "16:9" else "1:1",
            "audio": {"enabled": not audio, "mode": "ambient"},
        },
    )
    assert body["prompt"] == prompt
    assert body["duration"] == duration
    assert body["quality"] == quality
    assert body["aspect_ratio"] == aspect
    assert body["generate_audio_switch"] is audio
    assert [item["img_id"] for item in body["image_references"]] == [REF_A, REF_B]
    assert [item.get("ref_name") for item in body["image_references"]] == [
        "character",
        "room",
    ]


def test_minimax_ratio_and_resolution_aliases_also_prefer_explicit_values(registry):
    entry = _entry(registry, "minimax-video-h3-lite")
    prompt = "A cat walking through rain."
    body = _invoke(
        registry,
        entry,
        "wand_minimax_video_v2_generation",
        prompt,
        parameters={
            "prompt": prompt,
            "durationSeconds": 6,
            "aspectRatio": "16:9",
            "options": {"resolution": "768P"},
        },
        params={
            "duration_ms": 5000,
            "aspect_ratio": "9:16",
            "resolution": "1080p",
        },
    )
    assert body["ratio"] == "16:9"
    assert body["resolution"] == "768P"
    assert body["duration"] == 6
