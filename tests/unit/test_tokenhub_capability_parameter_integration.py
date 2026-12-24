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
REF = "https://example.test/ref.png"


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
    *,
    parameters: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    definition = next(
        item for item in entry.capability_definitions if item.code == capability_code
    )
    binding = next(
        item for item in definition.bindings if item.enabled and item.default_binding
    )
    request = ProviderRequest(
        task_id="task_validation",
        trace_id="trace_validation",
        provider="tencent",
        model=entry.model_name,
        prompt=str(parameters.get("prompt") or "a cat"),
        params={},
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
    calls: list[str] = []
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"task_id": "task_mock", "status": "queued"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        adapter.invoke(request)
    return (bodies[0] if bodies else {}), calls


def _assert_invalid(registry, entry, capability_code: str, parameters: dict[str, Any]) -> ProviderFailure:
    with pytest.raises(ProviderFailure) as raised:
        _invoke(registry, entry, capability_code, parameters=parameters)
    error = raised.value
    assert error.status_code == 400
    assert error.code == "capability_parameter_invalid"
    assert error.details["errors"]
    return error


def test_unknown_capability_parameter_is_rejected_before_vendor_call(registry):
    entry = _entry(registry, "wand-vega-image-lite")
    error = _assert_invalid(
        registry,
        entry,
        "wand_vega_images_generations",
        {"prompt": "a cat", "options": {"bogus_parameter": 1}},
    )
    assert any("unknown parameter 'bogus_parameter'" in item for item in error.details["errors"])


def test_invalid_choice_is_rejected_with_allowed_values(registry):
    entry = _entry(registry, "wand-vega-image-lite")
    error = _assert_invalid(
        registry,
        entry,
        "wand_vega_images_generations",
        {"prompt": "a cat", "options": {"output_format": "bmp"}},
    )
    assert any(
        "output_format" in item and "png" in item and "bmp" in item
        for item in error.details["errors"]
    )


def test_invalid_type_and_range_are_rejected(registry):
    entry = _entry(registry, "wand-vega-image-lite")
    error = _assert_invalid(
        registry,
        entry,
        "wand_vega_images_generations",
        {"prompt": "a cat", "options": {"output_compression": "not-a-number"}},
    )
    assert any("output_compression" in item for item in error.details["errors"])
    error = _assert_invalid(
        registry,
        entry,
        "wand_vega_images_generations",
        {"prompt": "a cat", "options": {"output_compression": 101}},
    )
    assert any(
        "output_compression" in item and "<= 100" in item
        for item in error.details["errors"]
    )


def test_rule_violation_is_rejected(registry):
    entry = _entry(registry, "kling-image-v4")
    error = _assert_invalid(
        registry,
        entry,
        "wand_kling_image_image_generation",
        {
            "prompt": "a cat",
            "options": {
                "settings": {
                    "result_type": "series",
                    "n": 1,
                    "resolution": "2k",
                }
            },
        },
    )
    assert any("not allowed" in item and "n" in item for item in error.details["errors"])


def test_valid_choices_and_aliases_still_reach_vendor(registry):
    entry = _entry(registry, "wand-vega-image-lite")
    body, calls = _invoke(
        registry,
        entry,
        "wand_vega_images_generations",
        parameters={
            "prompt": "a cat",
            "options": {
                "referenceImages": [REF],
                "output_format": "webp",
                "output_compression": 80,
            },
        },
    )
    assert calls == ["/v1/wand/vega-images/generations"]
    assert body["prompt"] == "a cat"
    assert body["output_format"] == "webp"
    assert body["output_compression"] == 80
    assert body["input"][0]["content"][0]["image_url"] == REF


def test_wand_prompt_limit_enforced_at_provider_boundary(registry):
    entry = _entry(registry, "wand-vega-image-lite")
    body, calls = _invoke(
        registry,
        entry,
        "wand_vega_images_generations",
        parameters={"prompt": "a" * 32_000},
    )
    assert calls == ["/v1/wand/vega-images/generations"]
    assert len(body["prompt"]) == 32_000

    with pytest.raises(ProviderFailure) as raised:
        _invoke(
            registry,
            entry,
            "wand_vega_images_generations",
            parameters={"prompt": "a" * 32_001},
        )
    error = raised.value
    assert error.code == "prompt_too_long"
    assert error.status_code == 422
    assert error.details["max_prompt_characters"] == 32_000
    assert error.details["actual_characters"] == 32_001
