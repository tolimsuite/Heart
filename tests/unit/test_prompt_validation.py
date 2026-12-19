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
