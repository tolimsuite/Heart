from __future__ import annotations

from app.capabilities.generation.orchestration.orchestrator import GenerationOrchestrator
from app.core.contracts import GenerationTaskRequest
from app.domain.models.model_registry import ModelCapabilities, ModelEntry, ModelRegistry


def _orchestrator() -> GenerationOrchestrator:
    orchestrator = object.__new__(GenerationOrchestrator)
    orchestrator.model_registry = ModelRegistry(
        models=[
            ModelEntry(
                provider="seedance",
                vendor="volcengine",
                model_name="doubao-seedance-2-5-260628",
                route_key="volcengine:doubao-seedance-2-5-260628",
                harness_product="seedance.video",
                status="active",
                capabilities=ModelCapabilities(),
            )
        ]
    )
    return orchestrator


def test_explicit_route_uses_its_harness_product_instead_of_legacy_mock_name() -> None:
    orchestrator = _orchestrator()
    request = GenerationTaskRequest(
        raw_prompt="a rainy street",
        route_key="VOLCENGINE:DOUBAO-SEEDANCE-2-5-260628",
        product="seedance_mock",
    )

    assert orchestrator._harness_product_for_route(request) == "seedance.video"


def test_route_without_harness_product_keeps_requested_product() -> None:
    orchestrator = _orchestrator()
    request = GenerationTaskRequest(raw_prompt="hello", product="deepseek.text")

    assert orchestrator._harness_product_for_route(request) == "deepseek.text"


def test_unknown_route_keeps_requested_product_for_normal_not_found_handling() -> None:
    orchestrator = _orchestrator()
    request = GenerationTaskRequest(
        raw_prompt="hello", route_key="volcengine:unknown", product="deepseek.text"
    )

    assert orchestrator._harness_product_for_route(request) == "deepseek.text"
