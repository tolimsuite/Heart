from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities.generation.prompt.enhancer import PromptEnhancer
from app.capabilities.generation.prompt.parser import PromptParser
from app.capabilities.generation.prompt.validator import (
    PromptValidationError,
    PromptValidator,
    audio_track_capability_applies,
)
from app.core.config.settings import Settings
from app.core.contracts import GenerationTaskRequest
from app.core.main import create_app
from app.domain.models.provider import ProviderRequest, ProviderResponse
from app.domain.ports.providers import ProviderAdapter

ROOT = Path(__file__).resolve().parents[2]

TTS_PROMPT = (
    "CORE-AUDIO-TTS-20261225: 你好，这是右手 AI 的语音合成验收，"
    "请用自然清晰的女声朗读。"
)
MUSIC_PROMPT = "CORE-AUDIO-MUSIC-20261225: 轻快温暖的民谣，木吉他，清晰女声"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


class _CapturingProvider(ProviderAdapter):
    provider_name = "tencent"
    configured = True
    health = "healthy"
    capabilities = {}

    def __init__(self) -> None:
        self.calls: list[ProviderRequest] = []

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        self.calls.append(request)
        return ProviderResponse(
            content="https://example.test/audio-result.mp3",
            artifact_uri="https://example.test/audio-result.mp3",
            provider=self.provider_name,
            model_version=request.model,
            metadata={"provider_status": "ok", "degraded": False},
        )


def _container(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "unit-test-only-not-a-real-key")
    container = create_app(_settings(tmp_path)).state.container
    provider = _CapturingProvider()
    container.provider_registry.register(provider)
    return container, provider


@pytest.mark.parametrize(
    ("product", "modalities", "expected"),
    [
        ("tokenhub.audio", ["audio"], False),
        ("tokenhub.audio", None, False),
        ("tokenhub.text", ["text"], False),
        ("tokenhub.image", ["image"], False),
        ("tokenhub.3d", ["3d"], False),
        ("tokenhub.video", ["video"], True),
        ("tokenhub.video", None, True),
        ("unknown_product", None, True),
    ],
)
def test_audio_track_gate_only_applies_to_video_products(
    product, modalities, expected
):
    capabilities = {} if modalities is None else {"output_modalities": modalities}
    assert (
        audio_track_capability_applies(
            SimpleNamespace(product=product, capabilities=capabilities)
        )
        is expected
    )


def _enhanced(prompt: str):
    schema = PromptEnhancer().enhance(PromptParser().parse(prompt))
    assert schema.audio["enabled"] is True
    return schema


def _profile(product: str, modalities: list[str], capabilities: dict | None = None):
    merged = {"supports_audio": False, "output_modalities": modalities}
    merged.update(capabilities or {})
    return SimpleNamespace(
        product=product,
        capabilities=merged,
        negative_constraints=["音画不同步"],
        sync_rules={"audio_video_sync": True},
    )


@pytest.mark.parametrize(
    ("product", "modalities"),
    [
        ("tokenhub.audio", ["audio"]),
        ("tokenhub.text", ["text"]),
        ("tokenhub.image", ["image"]),
    ],
)
def test_audio_prompt_does_not_fail_validation_for_non_video_products(
    product, modalities
):
    schema = _enhanced(TTS_PROMPT)
    harness = SimpleNamespace(
        rendered_prompt=TTS_PROMPT + " rendered",
        vendor_prompt=TTS_PROMPT,
        params={"sync_rules": {"audio_video_sync": True}},
    )
    result = PromptValidator().validate(
        schema, _profile(product, modalities), harness
    )
    assert result.passed is True


def test_video_audio_track_request_still_requires_supports_audio():
    schema = _enhanced(
        "A cat walks through rain with music, 5 seconds, 16:9"
    )
    profile = _profile(
        "tokenhub.video",
        ["video"],
        {
            "min_duration_ms": 1000,
            "max_duration_ms": 10000,
            "aspect_ratios": ["16:9"],
            "resolutions": ["1080p"],
        },
    )
    harness = SimpleNamespace(
        rendered_prompt=schema.raw_prompt + " rendered",
        vendor_prompt=schema.raw_prompt,
        params={
            "duration_ms": 5000,
            "aspect_ratio": "16:9",
            "resolution": "1080p",
            "sync_rules": {"audio_video_sync": True},
        },
    )
    with pytest.raises(PromptValidationError) as raised:
        PromptValidator().validate(schema, profile, harness)
    assert any(
        "audio requested but selected harness capabilities do not support audio"
        in item
        for item in raised.value.errors
    )


def test_tts_with_audio_prompt_reaches_selected_provider(tmp_path, monkeypatch):
    container, provider = _container(tmp_path, monkeypatch)
    # The raw prompt contains "audio", so the parser records audio intent;
    # that is input text for TTS, not a request for a video audio track.
    _enhanced(TTS_PROMPT)
    request = GenerationTaskRequest(
        tenant_id="right-hand",
        user_id="11",
        project_id="164",
        raw_prompt=TTS_PROMPT,
        product="tokenhub.audio",
        model="indextts-2",
        route_key="tencent:indextts-2",
        capability_code="text_to_speech",
        binding_code="default",
        parameters={
            "modelName": "indextts-2",
            "capabilityCode": "text_to_speech",
            "prompt": TTS_PROMPT,
            "options": {"ttsText": TTS_PROMPT, "pitch": 0},
        },
    )
    response = container.orchestrator.run_generation(request)
    assert response["status"] == "succeeded"
    assert response["routing"]["selected_provider"] == "tencent"
    assert response["routing"]["selected_model"] == "indextts-2"
    assert len(provider.calls) == 1
    sent = provider.calls[0]
    assert sent.model == "indextts-2"
    assert sent.prompt == TTS_PROMPT
    assert sent.metadata["capability_code"] == "text_to_speech"


def test_music_with_music_prompt_reaches_selected_provider(tmp_path, monkeypatch):
    container, provider = _container(tmp_path, monkeypatch)
    _enhanced(MUSIC_PROMPT)
    request = GenerationTaskRequest(
        tenant_id="right-hand",
        user_id="11",
        project_id="164",
        raw_prompt=MUSIC_PROMPT,
        product="tokenhub.audio",
        model="mureka-music-v9",
        route_key="tencent:mureka-music-v9",
        capability_code="wand_mureka_music_generation",
        binding_code="official",
        parameters={
            "modelName": "mureka-music-v9",
            "capabilityCode": "wand_mureka_music_generation",
            "prompt": MUSIC_PROMPT,
            "options": {
                "lyrics": "[Verse]\n星光落在海面\n微风轻轻唱",
                "gender": "female",
                "n": 1,
                "prompt": MUSIC_PROMPT,
            },
        },
    )
    response = container.orchestrator.run_generation(request)
    assert response["status"] == "succeeded"
    assert response["routing"]["selected_provider"] == "tencent"
    assert response["routing"]["selected_model"] == "mureka-music-v9"
    assert len(provider.calls) == 1
    sent = provider.calls[0]
    assert sent.model == "mureka-music-v9"
    assert sent.prompt == MUSIC_PROMPT
    assert sent.metadata["capability_code"] == "wand_mureka_music_generation"
