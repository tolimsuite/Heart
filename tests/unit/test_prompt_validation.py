from __future__ import annotations

import pytest

from app.capabilities.generation.prompt.enhancer import PromptEnhancer
from app.capabilities.generation.prompt.parser import PromptParser
from app.capabilities.generation.prompt.validator import PromptValidationError, PromptValidator


def test_validator_rejects_unenhanced_raw_prompt():
    schema = PromptParser().parse("生成雨夜街头视频，5秒，16:9")
    assert schema.enhanced is False

    class Profile:
        version = "v1"
        model_version = "seedance-mock-v1"
        capabilities = {
            "min_duration_ms": 1000,
            "max_duration_ms": 15000,
            "aspect_ratios": ["16:9", "9:16"],
            "resolutions": ["1080p", "720p"],
        }
        negative_constraints = ["音画不同步"]
        sync_rules = {"audio_video_sync": True, "max_av_offset_ms": 80}

    class Harness:
        rendered_prompt = schema.raw_prompt
        params = {
            "duration_ms": 5000,
            "aspect_ratio": "16:9",
            "resolution": "1080p",
            "sync_rules": {"audio_video_sync": True},
        }

    with pytest.raises(PromptValidationError) as error:
        PromptValidator().validate(schema, Profile(), Harness())
    assert any("enhanced" in item for item in error.value.errors)


def test_enhancer_marks_schema_enhanced():
    schema = PromptParser().parse("生成雨夜街头视频，5秒，16:9")
    enhanced = PromptEnhancer().enhance(schema)
    assert enhanced.enhanced is True
    assert enhanced.enhancement_notes

def test_validator_resolution_is_case_insensitive_and_rejects_unknown():
    schema = PromptEnhancer().enhance(
        PromptParser().parse("A small blue circle on a plain white background.")
    )

    class Profile:
        version = "v1"
        model_version = "hy-image-v3.5"
        capabilities = {
            "resolutions": ["1K", "2K", "4K"],
            "supports_audio": False,
            "supports_reference_image": False,
            "supports_first_last_frame": False,
        }
        negative_constraints = ["音画不同步"]
        sync_rules = {"audio_video_sync": True}

    def harness(resolution: str):
        class Harness:
            rendered_prompt = schema.raw_prompt + " rendered"
            params = {
                "resolution": resolution,
                "sync_rules": {"audio_video_sync": True},
            }
        return Harness()

    for value in ("2k", "2K", "4k", "1k"):
        result = PromptValidator().validate(schema, Profile(), harness(value))
        assert result.passed is True

    with pytest.raises(PromptValidationError) as error:
        PromptValidator().validate(schema, Profile(), harness("8K"))
    assert any("resolution '8K'" in item for item in error.value.errors)


def test_validator_treats_memory_annotations_as_context_not_reference_images():
    schema = PromptEnhancer().enhance(
        PromptParser().parse("A small blue circle on a plain white background.")
    )

    class Profile:
        version = "v1"
        model_version = "pixverse-video-v5.6"
        capabilities = {"supports_reference_image": False}
        negative_constraints = ["音画不同步"]
        sync_rules = {"audio_video_sync": True}

    class Harness:
        rendered_prompt = schema.raw_prompt + " rendered"
        params = {"sync_rules": {"audio_video_sync": True}}

    memory_only = schema.model_copy(
        update={
            "references": [
                {
                    "type": "memory",
                    "memory_id": "mem_previous_artifact",
                    "memory_type": "artifact_memory",
                    "summary": "previous generated artifact",
                }
            ]
        }
    )
    result = PromptValidator().validate(memory_only, Profile(), Harness())
    assert result.passed is True

    # Actual model input references must still require the model capability.
    user_reference = schema.model_copy(
        update={"references": [{"type": "reference_image", "uri": "https://example.test/ref.png"}]}
    )
    with pytest.raises(PromptValidationError) as error:
        PromptValidator().validate(user_reference, Profile(), Harness())
    assert any("reference images" in item for item in error.value.errors)
