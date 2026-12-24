from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.domain.models.model_registry import (
    ModelCapabilityDefinition,
    ModelProtocolBinding,
)
from app.infrastructure.providers.parameter_validation import (
    CapabilityParameterError,
    validate_capability_parameters,
)

ROOT = Path(__file__).resolve().parents[2]


def _definition(
    parameters: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    bindings: list[ModelProtocolBinding] | None = None,
) -> ModelCapabilityDefinition:
    return ModelCapabilityDefinition(
        code="test_capability",
        parameters=parameters or [],
        rules=rules or [],
        bindings=bindings or [],
    )


def _errors(
    definition: ModelCapabilityDefinition,
    resolved: dict[str, Any],
    supplied_keys: set[str] | None = None,
) -> list[str]:
    with pytest.raises(CapabilityParameterError) as captured:
        validate_capability_parameters(definition, resolved, supplied_keys)
    return captured.value.errors


def _real_definition(
    filename: str,
    model_name: str,
    capability_code: str,
) -> ModelCapabilityDefinition:
    payload = json.loads(
        (ROOT / "configs" / "models" / filename).read_text(encoding="utf-8")
    )
    model = next(item for item in payload["models"] if item["model_name"] == model_name)
    capability = next(
        item for item in model["capability_definitions"] if item["code"] == capability_code
    )
    return ModelCapabilityDefinition.model_validate(capability)


def test_valid_values_pass_with_choices_bounds_and_nested_properties() -> None:
    definition = _definition(
        parameters=[
            {"name": "prompt", "type": "string", "required": True},
            {
                "name": "resolution",
                "type": "string",
                "required": False,
                "choices": ["2k", "4k"],
            },
            {"name": "n", "type": "integer", "required": False, "minimum": 1, "maximum": 9},
            {
                "name": "settings",
                "type": "object",
                "required": False,
                "properties": [
                    {"name": "result_type", "type": "string", "choices": ["single", "series"]},
                    {"name": "temperature", "type": "number", "minimum": 0, "maximum": 1},
                ],
            },
        ]
    )

    validate_capability_parameters(
        definition,
        {
            "prompt": "a cat on a windowsill",
            "resolution": "4k",
            "n": 3,
            "settings": {"result_type": "series", "temperature": 0.5},
        },
        {"prompt", "resolution", "n", "settings"},
    )


def test_invalid_choice_reports_parameter_and_allowed_values() -> None:
    definition = _definition(
        parameters=[
            {"name": "resolution", "type": "string", "choices": ["2k", "4k"]},
        ]
    )

    errors = _errors(definition, {"resolution": "8k"}, {"resolution"})

    assert errors == [
        "invalid value for parameter 'resolution': '8k' is not one of ['2k', '4k']"
    ]


def test_unknown_parameter_detects_only_unrecognized_keys() -> None:
    binding = ModelProtocolBinding(
        code="official",
        protocol="test",
        default_binding=True,
        fixed_parameters={"task_type": "text2image"},
        parameter_mapping={"imageUrlAlias": "image_url"},
        mappings=[
            {"source": "negative_prompt", "target": "negative_prompt", "type": "string"},
        ],
    )
    definition = _definition(
        parameters=[{"name": "prompt", "type": "string", "required": True}],
        bindings=[binding],
    )
    supplied = {
        "prompt",
        "bogus",
        "_right_hand_trace",
        "_right_hand_internal",
        "referenceImages",
        "referenceVideos",
        "referenceAudios",
        "image_references",
        "video_references",
        "audio_references",
        "imageUrl",
        "image_url",
        "imageUrls",
        "image_urls",
        "referenceImageUrl",
        "reference_image_url",
        "first_frame_url",
        "last_frame_url",
        "lastFrameImageUrl",
        "aspectRatio",
        "durationSeconds",
        "duration_seconds",
        "generate_audio",
        "generate_audio_switch",
        "quality",
        "options",
        "settings",
        "extra",
        "payload",
        "negative_prompt",
        "task_type",
        "imageUrlAlias",
        "image_url",
    }

    errors = _errors(definition, {"prompt": "hello"}, supplied)

    assert errors == ["unknown parameter 'bogus'"]


def test_unknown_nested_property_is_reported_with_parent_path() -> None:
    definition = _definition(
        parameters=[
            {
                "name": "settings",
                "type": "object",
                "properties": [
                    {"name": "result_type", "type": "string", "choices": ["single", "series"]},
                ],
            }
        ]
    )

    errors = _errors(
        definition,
        {"settings": {"result_type": "single", "mystery": 1}},
        {"settings"},
    )

    assert errors == ["unknown parameter 'settings.mystery'"]


def test_type_errors_cover_integer_boolean_array_and_string() -> None:
    definition = _definition(
        parameters=[
            {"name": "n", "type": "integer"},
            {"name": "flag", "type": "boolean"},
            {"name": "images", "type": "array"},
            {"name": "label", "type": "string"},
        ]
    )

    errors = _errors(
        definition,
        {"n": "abc", "flag": 1, "images": "not-an-array", "label": 123},
        {"n", "flag", "images", "label"},
    )

    assert "invalid type for parameter 'n': expected integer, got string" in errors
    assert "invalid type for parameter 'flag': expected boolean, got integer" in errors
    assert "invalid type for parameter 'images': expected array, got string" in errors
    assert "invalid type for parameter 'label': expected string, got integer" in errors


def test_missing_required_parameter_and_nested_required_property() -> None:
    prompt_definition = _definition(
        parameters=[{"name": "prompt", "type": "string", "required": True}]
    )
    assert _errors(prompt_definition, {}) == ["missing required parameter 'prompt'"]

    nested_definition = _definition(
        parameters=[
            {
                "name": "implicit_label",
                "type": "object",
                "required": False,
                "properties": [
                    {"name": "producer_id", "type": "string", "required": True},
                ],
            }
        ]
    )
    assert _errors(nested_definition, {"implicit_label": {}}) == [
        "missing required parameter 'implicit_label.producer_id'"
    ]


def test_minimum_and_maximum_bounds() -> None:
    definition = _definition(
        parameters=[{"name": "n", "type": "integer", "minimum": 1, "maximum": 9}]
    )

    below = _errors(definition, {"n": 0})
    above = _errors(definition, {"n": 10})

    assert below == ["parameter 'n' must be >= 1"]
    assert above == ["parameter 'n' must be <= 9"]


def test_rule_forbids_n_when_result_type_is_series() -> None:
    definition = _definition(
        parameters=[
            {
                "name": "settings",
                "type": "object",
                "properties": [
                    {"name": "result_type", "type": "string", "choices": ["single", "series"]},
                    {"name": "n", "type": "integer", "minimum": 1, "maximum": 9},
                ],
            }
        ],
        rules=[
            {
                "label": "Official limit: n is ignored when result_type=series",
                "match": "all",
                "conditions": [
                    {"field": "settings.result_type", "operator": "eq", "value": "series"},
                ],
                "actions": [{"field": "settings.n", "operator": "forbidden"}],
            }
        ],
    )

    errors = _errors(
        definition,
        {"settings": {"result_type": "series", "n": 2}},
        {"settings"},
    )

    assert errors == [
        "Official limit: n is ignored when result_type=series: parameter 'settings.n' is not allowed"
    ]


def test_skip_llm_rule_requires_and_narrows_generation_mode() -> None:
    definition = _definition(
        parameters=[
            {
                "name": "generation_mode",
                "type": "string",
                "choices": [
                    "single_realistic",
                    "single_non_realistic",
                    "multi",
                ],
            },
            {
                "name": "skip_llm",
                "type": "object",
                "properties": [
                    {
                        "name": "value",
                        "type": "boolean",
                        "required": True,
                        "choices": ["true", "false"],
                    }
                ],
            },
        ],
        rules=[
            {
                "label": "Official limit: skip_llm requires an explicitly selected single-image generation_mode",
                "match": "all",
                "conditions": [{"field": "skip_llm.value", "operator": "eq", "value": True}],
                "actions": [{"field": "generation_mode", "operator": "required"}],
            },
            {
                "label": "Official limit: skip_llm only supports explicitly selected single_ image modes",
                "match": "all",
                "conditions": [{"field": "skip_llm.value", "operator": "eq", "value": True}],
                "actions": [
                    {
                        "field": "generation_mode",
                        "operator": "choices",
                        "value": ["single_realistic", "single_non_realistic"],
                    }
                ],
            },
        ],
    )

    missing = _errors(definition, {"skip_llm": {"value": True}}, {"skip_llm"})
    assert missing == [
        "Official limit: skip_llm requires an explicitly selected single-image generation_mode: parameter 'generation_mode' is required"
    ]

    invalid = _errors(
        definition,
        {"generation_mode": "multi", "skip_llm": {"value": True}},
        {"generation_mode", "skip_llm"},
    )
    assert invalid == [
        "Official limit: skip_llm only supports explicitly selected single_ image modes: "
        "invalid value for parameter 'generation_mode': 'multi' is not one of "
        "['single_realistic', 'single_non_realistic']"
    ]


def test_missing_materials_image_count_does_not_misjudge_combined_rule() -> None:
    definition = _definition(
        parameters=[{"name": "settings", "type": "object"}],
        rules=[
            {
                "label": "Official limits combined: first+last frames only support 720p while audio=native only supports 1080p",
                "match": "all",
                "conditions": [
                    {"field": "materials.imageCount", "operator": "gte", "value": 2},
                    {"field": "settings.audio", "operator": "eq", "value": "native"},
                ],
                "actions": [
                    {"field": "settings.audio", "operator": "choices", "value": ["off"]},
                ],
            }
        ],
    )

    validate_capability_parameters(
        definition,
        {"settings": {"audio": "native", "resolution": "1080p"}},
        {"settings"},
    )

    errors = _errors(
        definition,
        {
            "settings": {"audio": "native", "resolution": "720p"},
            "materials": {"imageCount": 2},
        },
        {"settings", "materials"},
    )
    assert errors == [
        "Official limits combined: first+last frames only support 720p while audio=native only supports 1080p: "
        "invalid value for parameter 'settings.audio': 'native' is not one of ['off']"
    ]


def test_real_kling_image_v4_definition_applies_series_rule() -> None:
    definition = _real_definition(
        "registry.tokenhub.kling.json",
        "kling-image-v4",
        "wand_kling_image_image_generation",
    )

    validate_capability_parameters(
        definition,
        {
            "contents": [{"type": "prompt", "text": "a cat"}],
            "settings": {"result_type": "series", "series_amount": "4"},
        },
        {"contents", "settings"},
    )

    errors = _errors(
        definition,
        {
            "contents": [{"type": "prompt", "text": "a cat"}],
            "settings": {"result_type": "series", "n": 2},
        },
        {"contents", "settings"},
    )
    assert any("result_type=series" in error and "settings.n" in error for error in errors)


def test_real_hy_image_definition_applies_skip_llm_rules() -> None:
    definition = _real_definition(
        "registry.tokenhub.hunyuan.json",
        "hy-image-v3.5",
        "wand_hunyuan_image_generation_text_to_image",
    )

    missing = _errors(
        definition,
        {
            "messages": [{"role": "user", "content": "hello"}],
            "skip_llm": {"value": True},
        },
        {"messages", "skip_llm"},
    )
    assert any("generation_mode" in error and "required" in error for error in missing)

    invalid = _errors(
        definition,
        {
            "messages": [{"role": "user", "content": "hello"}],
            "generation_mode": "multi",
            "skip_llm": {"value": True},
        },
        {"messages", "generation_mode", "skip_llm"},
    )
    assert any("single_ image modes" in error and "multi" in error for error in invalid)

    validate_capability_parameters(
        definition,
        {
            "messages": [{"role": "user", "content": "hello"}],
            "generation_mode": "single_realistic",
            "skip_llm": {"value": True},
        },
        {"messages", "generation_mode", "skip_llm"},
    )
