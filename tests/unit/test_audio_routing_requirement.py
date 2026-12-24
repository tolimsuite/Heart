from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.capabilities.generation.routing.router import capability_mismatches
from app.core.config.settings import Settings
from app.core.main import create_app
from app.core.contracts import GenerationTaskRequest


ROOT = Path(__file__).resolve().parents[2]


def test_kling_video_route_is_eligible_without_audio_intent(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TENCENT_API_KEY", "unit-test-only-not-a-real-key")
    data = tmp_path / "data"
    settings = Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "audio-routing.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_routing_enabled=True,
    )
    app = create_app(settings)
    container = app.state.container
    registry = container.model_registry
    entry = registry.by_route_key("tencent:kling-video-v4")[0]
    assert entry.capabilities.supports_audio is False
    profile = container.harness_engine.load_profile("tokenhub.video")
    assert profile.sync_rules.get("require_audio_track") is True

    request = GenerationTaskRequest(
        tenant_id="right-hand",
        user_id="3",
        raw_prompt="A red ball bounces on a wooden table.",
        product="tokenhub.video",
        model="kling-video-v4",
        route_key="tencent:kling-video-v4",
        capability_code="video_generation",
        binding_code="default",
        parameters={"prompt": "A red ball bounces on a wooden table."},
    )
    harness_result = SimpleNamespace(
        params={"resolution": "720p", "duration_ms": 5000, "aspect_ratio": "16:9"},
        metadata={},
    )
    silent = SimpleNamespace(
        duration_ms=5000,
        aspect_ratio="16:9",
        audio={"enabled": False, "mode": "none"},
        references=[],
    )
    context = container.orchestrator._build_routing_context(
        request=request,
        profile=profile,
        enhanced=silent,
        harness_result=harness_result,
        task_id="task_audio_route",
        trace_id="trace_audio_route",
    )
    assert context.requirements.requires_audio is False
    mismatches = capability_mismatches(entry, context.requirements)
    assert "audio_not_supported" not in mismatches
    decision = container.model_router.select(context)
    kling_attempt = next(
        (item for item in decision.model_dump().get("attempts", []) if item.get("key") == "tencent:kling-video-v4"),
        None,
    )
    assert decision.selected is not None, json.dumps(kling_attempt, ensure_ascii=False)
    assert decision.selected.key == "tencent:kling-video-v4"

    # Explicitly requesting generated audio must still enforce model capability.
    requesting_audio = SimpleNamespace(
        duration_ms=5000,
        aspect_ratio="16:9",
        audio={"enabled": True, "mode": "voiceover"},
        references=[],
    )
    audio_context = container.orchestrator._build_routing_context(
        request=request,
        profile=profile,
        enhanced=requesting_audio,
        harness_result=harness_result,
        task_id="task_audio_route",
        trace_id="trace_audio_route",
    )
    assert audio_context.requirements.requires_audio is True
    assert "audio_not_supported" in capability_mismatches(entry, audio_context.requirements)


def test_memory_annotations_do_not_require_reference_image_capability(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("TENCENT_API_KEY", "unit-test-only-not-a-real-key")
    data = tmp_path / "data"
    settings = Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "memory-reference-routing.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_routing_enabled=True,
    )
    container = create_app(settings).state.container
    entry = container.model_registry.by_route_key("tencent:kling-video-v3")[0]
    assert entry.capabilities.supports_reference_image is False
    profile = container.harness_engine.load_profile("tokenhub.video")
    request = GenerationTaskRequest(
        tenant_id="right-hand",
        user_id="3",
        raw_prompt="A red ball bounces on a wooden table.",
        product="tokenhub.video",
        model="kling-video-v3",
        route_key="tencent:kling-video-v3",
        capability_code="wand_kling_text_to_video",
        parameters={"prompt": "A red ball bounces on a wooden table."},
    )
    harness_result = SimpleNamespace(
        params={"resolution": "720p", "duration_ms": 5000, "aspect_ratio": "16:9"},
        metadata={},
    )
    memory_annotation = {
        "type": "memory",
        "memory_id": "mem_previous_artifact",
        "memory_type": "artifact_memory",
    }
    enhanced = SimpleNamespace(
        duration_ms=5000,
        aspect_ratio="16:9",
        audio={"enabled": True, "mode": "none"},
        references=[memory_annotation],
    )
    context = container.orchestrator._build_routing_context(
        request=request,
        profile=profile,
        enhanced=enhanced,
        harness_result=harness_result,
        task_id="task_memory_reference_route",
        trace_id="trace_memory_reference_route",
    )
    assert context.requirements.requires_reference_image is False
    mismatches = capability_mismatches(entry, context.requirements)
    assert "reference_image_not_supported" not in mismatches

    enhanced.references = [{"type": "reference_image", "uri": "https://example.test/ref.png"}]
    user_reference_context = container.orchestrator._build_routing_context(
        request=request,
        profile=profile,
        enhanced=enhanced,
        harness_result=harness_result,
        task_id="task_user_reference_route",
        trace_id="trace_user_reference_route",
    )
    assert user_reference_context.requirements.requires_reference_image is True
    assert "reference_image_not_supported" in capability_mismatches(
        entry, user_reference_context.requirements
    )
