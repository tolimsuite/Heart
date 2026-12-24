from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.capabilities.generation.orchestration.orchestrator import (
    GenerationOrchestrator,
    _ensure_prompt_within_limit,
)
from app.core.config.settings import Settings
from app.core.contracts import GenerationTaskRequest, MAX_RAW_PROMPT_CHARS
from app.domain.errors import ValidationError
from app.infrastructure.providers.model_registry import load_model_registry

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    return load_model_registry(_settings(tmp_path))


@pytest.mark.parametrize("length", [20_000, 20_001, 32_000])
def test_generation_request_accepts_prompt_below_transport_cap(length: int) -> None:
    request = GenerationTaskRequest(raw_prompt="a" * length)
    assert len(request.raw_prompt) == length


def test_generation_request_rejects_prompt_above_transport_cap() -> None:
    with pytest.raises(PydanticValidationError):
        GenerationTaskRequest(raw_prompt="a" * (MAX_RAW_PROMPT_CHARS + 1))


@pytest.mark.parametrize("length", [20_000, 20_001, 32_000])
def test_model_prompt_limit_accepts_32000_boundary(length: int) -> None:
    _ensure_prompt_within_limit("a" * length, 32_000, "wand-vega-image-lite")


def test_model_prompt_limit_rejects_32001_with_readable_business_error() -> None:
    with pytest.raises(ValidationError) as raised:
        _ensure_prompt_within_limit("a" * 32_001, 32_000, "wand-vega-image-lite")
    error = raised.value
    assert error.status_code == 422
    assert error.code == "validation_error"
    assert error.details["max_prompt_characters"] == 32_000
    assert error.details["actual_characters"] == 32_001
    assert "32001" in error.message and "32000" in error.message
    assert "Traceback" not in error.message


def test_wand_image_effective_limit_comes_from_selected_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _registry(tmp_path, monkeypatch)
    request = GenerationTaskRequest(
        raw_prompt="a" * 32_000,
        route_key="tencent:wand-vega-image-lite",
        capability_code="wand_vega_images_generations",
        binding_code="official",
    )
    dummy = object.__new__(GenerationOrchestrator)
    dummy.settings = _settings(tmp_path)
    dummy.model_registry = registry
    limit, model = GenerationOrchestrator._effective_prompt_limit(
        dummy, request, SimpleNamespace(provider="tencent")
    )
    assert limit == 32_000
    assert model == "wand-vega-image-lite"


def test_model_without_declared_limit_keeps_configured_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _registry(tmp_path, monkeypatch)
    entry = next(
        item
        for item in registry.models
        if item.model_name == "hy-image-v3.5-preview"
    )
    request = GenerationTaskRequest(
        raw_prompt="a" * 20_001,
        route_key=entry.route_key,
        capability_code=entry.capability_definitions[0].code,
        binding_code=entry.capability_definitions[0].bindings[0].code,
    )
    dummy = object.__new__(GenerationOrchestrator)
    dummy.settings = _settings(tmp_path, max_prompt_chars=20_000)
    dummy.model_registry = registry
    limit, _model = GenerationOrchestrator._effective_prompt_limit(
        dummy, request, SimpleNamespace(provider="tencent")
    )
    assert limit == 20_000
    with pytest.raises(ValidationError):
        _ensure_prompt_within_limit(
            request.raw_prompt, limit, entry.model_name
        )


def test_vendor_prompt_defaults_to_raw_and_is_opt_in_for_enhancement(
    tmp_path: Path,
) -> None:
    request = GenerationTaskRequest(raw_prompt="用户原始提示词")
    harness_result = SimpleNamespace(rendered_prompt="TokenHub image harness v1\nUser request:\n用户原始提示词")
    fidelity = object.__new__(GenerationOrchestrator)
    fidelity.settings = _settings(tmp_path)
    assert GenerationOrchestrator._select_vendor_prompt(
        fidelity, request, harness_result
    ) == "用户原始提示词"
    enhanced = object.__new__(GenerationOrchestrator)
    enhanced.settings = _settings(tmp_path, prompt_enhancement_enabled=True)
    assert GenerationOrchestrator._select_vendor_prompt(
        enhanced, request, harness_result
    ) == harness_result.rendered_prompt


def test_opt_in_enhancement_falls_back_to_raw_when_it_exceeds_limit(
    tmp_path: Path,
) -> None:
    request = GenerationTaskRequest(raw_prompt="a" * 30_000)
    harness_result = SimpleNamespace(rendered_prompt="h" * 32_001, metadata={})
    orchestrator = object.__new__(GenerationOrchestrator)
    orchestrator.settings = _settings(
        tmp_path, prompt_enhancement_enabled=True
    )
    vendor = GenerationOrchestrator._bounded_vendor_prompt(
        orchestrator, request, harness_result, 32_000
    )
    assert vendor == request.raw_prompt
    assert harness_result.metadata["prompt_enhancement_discarded"] == (
        "max_prompt_characters"
    )
