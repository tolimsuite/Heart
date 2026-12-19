from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.capabilities.generation.routing.router import DefaultModelRouter
from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelCapabilityDefinition,
    ModelEntry,
    ModelFieldMapping,
    ModelProtocolBinding,
    ModelRegistry,
    builtin_model_registry,
)
from app.domain.models.model_routing import RoutingContext, RoutingRequirements
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.status import DegradationTracker


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _definition_payload() -> dict[str, Any]:
    return {
        "code": "video_generation",
        "label": "Video generation",
        "generateMode": "text_to_video",
        "enabled": True,
        "defaultCapability": True,
        "evidenceStatus": "VERIFIED",
        "sourceUrls": ["https://example.test/seedance/docs"],
        "parameters": [
            {
                "name": "duration",
                "label": "Duration",
                "type": "integer",
                "defaultValue": 5,
                "minimum": 2,
                "maximum": 12,
                "choices": [4, 5, 8, 10, 12],
                "customParameterFlag": True,
            }
        ],
        "rules": [
            {
                "label": "last frame needs first frame",
                "match": "all",
                "conditions": [{"field": "last_frame", "operator": "present"}],
                "actions": [{"field": "first_frame", "operator": "required"}],
            }
        ],
        "presentation": {"supportsTextInput": True},
        "bindings": [
            {
                "code": "official",
                "protocol": "seedance-video",
                "upstreamModel": "doubao-seedance-1-0-pro-250528",
                "apiSuffix": "/contents/generations/tasks",
                "apiVersion": "v3",
                "taskQuerySuffix": "/contents/generations/tasks/{task_id}",
                "defaultBinding": True,
                "enabled": True,
                "capability": {"sizeOptions": ["480p", "720p"], "supportsAudio": True},
                "presentation": {"hidden": False},
                "fixedParameters": {"watermark": False},
                "parameterMapping": {"duration": "duration"},
                "mappings": [
                    {"source": "prompt", "target": "content[0].text", "type": "string"},
                    {"source": "duration", "target": "duration", "type": "integer"},
                ],
                "customBindingFlag": "kept",
            }
        ],
        "customDefinitionFlag": {"kept": True},
    }


def test_capability_definitions_default_to_empty_without_breaking_existing_entries() -> None:
    entry = ModelEntry(provider="legacy", model_name="legacy-model")
    assert entry.capability_definitions == []
    dumped = entry.model_dump()
    assert dumped["capability_definitions"] == []
    assert "capabilityDefinitions" not in dumped
    assert dumped["route_key"] == "legacy:legacy-model"

    legacy = ModelEntry.model_validate(
        {"provider": "legacy", "model_name": "legacy-model", "route_key": "legacy.route"}
    )
    assert legacy.capability_definitions == []
    assert (
        ModelRegistry(models=[legacy]).to_public()["models"][0]["capability_definitions"]
        == []
    )
    assert all(
        not item.capability_definitions for item in builtin_model_registry().models
    )


def test_capability_definitions_roundtrip_camel_case_parameters_and_mappings() -> None:
    payload = _definition_payload()
    entry = ModelEntry.model_validate(
        {
            "provider": "seedance",
            "model_name": "seedance-1-0-pro",
            "capability_definitions": [payload],
            "upstream": {"base_url": "https://upstream.example/api"},
        }
    )
    definition = entry.capability_definitions[0]
    assert isinstance(definition, ModelCapabilityDefinition)
    assert definition.code == "video_generation"
    assert definition.generate_mode == "text_to_video"
    assert definition.default_capability is True
    assert definition.evidence_status == "VERIFIED"
    assert definition.source_urls == payload["sourceUrls"]
    assert definition.parameters == payload["parameters"]
    assert definition.rules == payload["rules"]
    assert definition.presentation == {"supportsTextInput": True}
    assert definition.customDefinitionFlag == {"kept": True}

    binding = definition.bindings[0]
    assert isinstance(binding, ModelProtocolBinding)
    assert binding.upstream_model == "doubao-seedance-1-0-pro-250528"
    assert binding.api_suffix == "/contents/generations/tasks"
    assert binding.api_version == "v3"
    assert binding.task_query_suffix == "/contents/generations/tasks/{task_id}"
    assert binding.default_binding is True
    assert binding.enabled is True
    assert binding.capability == payload["bindings"][0]["capability"]
    assert binding.presentation == {"hidden": False}
    assert binding.fixed_parameters == {"watermark": False}
    assert binding.parameter_mapping == {"duration": "duration"}
    assert isinstance(binding.mappings[0], ModelFieldMapping)
    assert binding.mappings[0].source == "prompt"
    assert binding.mappings[0].target == "content[0].text"
    assert binding.mappings[0].type == "string"
    assert binding.customBindingFlag == "kept"

    dumped = entry.model_dump()
    dumped_definition = dumped["capability_definitions"][0]
    assert dumped["route_key"] == "seedance:seedance-1-0-pro"
    assert "routeKey" not in dumped
    assert set(dumped_definition) == {
        "code",
        "label",
        "generateMode",
        "enabled",
        "defaultCapability",
        "evidenceStatus",
        "sourceUrls",
        "parameters",
        "rules",
        "presentation",
        "bindings",
        "customDefinitionFlag",
    }
    assert dumped_definition["generateMode"] == "text_to_video"
    assert dumped_definition["defaultCapability"] is True
    assert dumped_definition["parameters"] == payload["parameters"]
    assert dumped_definition["rules"] == payload["rules"]
    assert dumped_definition["customDefinitionFlag"] == {"kept": True}
    assert "generate_mode" not in dumped_definition
    assert "default_capability" not in dumped_definition
    assert "source_urls" not in dumped_definition

    dumped_binding = dumped_definition["bindings"][0]
    assert set(dumped_binding) == {
        "code",
        "protocol",
        "upstreamModel",
        "apiSuffix",
        "apiVersion",
        "taskQuerySuffix",
        "defaultBinding",
        "enabled",
        "capability",
        "presentation",
        "fixedParameters",
        "parameterMapping",
        "mappings",
        "customBindingFlag",
    }
    assert dumped_binding["upstreamModel"] == "doubao-seedance-1-0-pro-250528"
    assert dumped_binding["apiSuffix"] == "/contents/generations/tasks"
    assert dumped_binding["apiVersion"] == "v3"
    assert dumped_binding["taskQuerySuffix"] == "/contents/generations/tasks/{task_id}"
    assert dumped_binding["defaultBinding"] is True
    assert dumped_binding["fixedParameters"] == {"watermark": False}
    assert dumped_binding["parameterMapping"] == {"duration": "duration"}
    assert dumped_binding["mappings"] == payload["bindings"][0]["mappings"]
    assert dumped_binding["customBindingFlag"] == "kept"
    assert "upstream_model" not in dumped_binding
    assert "api_suffix" not in dumped_binding
    assert "default_binding" not in dumped_binding
    assert "fixed_parameters" not in dumped_binding
    assert "parameter_mapping" not in dumped_binding

    roundtripped = ModelCapabilityDefinition.model_validate(dumped_definition)
    assert roundtripped == definition
    assert roundtripped.parameters == definition.parameters
    assert roundtripped.bindings[0].mappings == binding.mappings
    assert roundtripped.bindings[0].parameter_mapping == binding.parameter_mapping
    assert roundtripped.model_dump(by_alias=True) == dumped_definition
    assert ModelEntry.model_validate(dumped) == entry

    # Internal Python call sites keep snake_case fields while API dumps are camelCase.
    named = ModelCapabilityDefinition(
        code="named", generate_mode="snake_case", default_capability=True
    )
    assert named.model_dump(by_alias=True)["generateMode"] == "snake_case"
    assert named.model_dump(by_alias=True)["defaultCapability"] is True
    assert "route_key" in entry.model_dump(by_alias=True)
    assert "routeKey" not in entry.model_dump(by_alias=True)


def test_capability_definition_validation_rejects_bad_shapes_and_keeps_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ModelEntry(provider="p", model_name="m", capability_definitions={"code": "x"})
    with pytest.raises(ValidationError):
        ModelCapabilityDefinition.model_validate({"parameters": "not-a-list"})
    with pytest.raises(ValidationError):
        ModelCapabilityDefinition.model_validate({"enabled": "not-a-bool"})

    definition = ModelCapabilityDefinition.model_validate({"code": "c", "unknownField": 1})
    assert definition.enabled is True
    assert definition.default_capability is False
    assert definition.source_urls == []
    assert definition.parameters == []
    assert definition.rules == []
    assert definition.presentation == {}
    assert definition.bindings == []
    assert definition.model_dump(by_alias=True)["unknownField"] == 1

    binding = ModelProtocolBinding.model_validate({"code": "b", "unknownField": 2})
    assert binding.default_binding is False
    assert binding.enabled is True
    assert binding.capability == {}
    assert binding.presentation == {}
    assert binding.fixed_parameters == {}
    assert binding.parameter_mapping == {}
    assert binding.mappings == []
    assert binding.model_dump(by_alias=True)["unknownField"] == 2


def test_capability_definition_tolerates_explicit_null_defaults() -> None:
    definition = ModelCapabilityDefinition.model_validate(
        {
            "code": "video",
            "generateMode": None,
            "sourceUrls": None,
            "presentation": None,
            "bindings": [
                {
                    "code": "b",
                    "apiSuffix": None,
                    "mappings": None,
                    "capability": None,
                    "fixedParameters": None,
                }
            ],
        }
    )
    assert definition.generate_mode == ""
    assert definition.source_urls == []
    assert definition.presentation == {}
    binding = definition.bindings[0]
    assert binding.api_suffix == ""
    assert binding.mappings == []
    assert binding.capability == {}
    assert binding.fixed_parameters == {}


def test_loader_and_api_accept_registry_with_capability_definitions(tmp_path: Path) -> None:
    path = tmp_path / "registry.custom.json"
    path.write_text(
        json.dumps(
            {
                "version": "v2",
                "models": [
                    {
                        "provider": "seedance",
                        "model_name": "seedance-1-0-pro",
                        "route_key": "right-hand.video.seedance-pro",
                        "capability_definitions": [_definition_payload()],
                        "upstream": {"base_url": "https://upstream.example/api"},
                    },
                    {
                        "provider": "mock",
                        "model_name": "legacy-mock",
                        "route_key": "right-hand.video.mock",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    settings = _settings(tmp_path, model_registry_path=str(path))
    registry = load_model_registry(settings, DegradationTracker())
    assert registry.degraded is False
    assert registry.source == "config"
    by_name = {entry.model_name: entry for entry in registry.models}
    assert (
        by_name["seedance-1-0-pro"].capability_definitions[0].generate_mode
        == "text_to_video"
    )
    assert by_name["legacy-mock"].capability_definitions == []
    public = registry.to_public()
    assert public["models"][0]["capability_definitions"][0]["generateMode"] == "text_to_video"

    app = create_app(settings)
    with TestClient(app) as client:
        body = client.get("/api/v1/models/registry").json()
        items = {item["model_name"]: item for item in body["items"]}
        assert items["seedance-1-0-pro"]["capability_definitions"][0]["bindings"][0][
            "apiSuffix"
        ] == "/contents/generations/tasks"
        assert items["legacy-mock"]["capability_definitions"] == []
        assert all("upstream" not in item for item in body["items"])
        assert items["seedance-1-0-pro"]["relay_ready"] is True


def test_route_selection_is_unchanged_when_definitions_are_present() -> None:
    with_definitions = ModelEntry(
        provider="seedance",
        model_name="seedance-1-0-pro",
        route_key="right-hand.video.seedance-pro",
        priority=90,
        capabilities=ModelCapabilities(max_duration_ms=60_000, min_duration_ms=1_000),
        capability_definitions=[_definition_payload()],
    )
    other = ModelEntry(
        provider="other",
        model_name="other-model",
        route_key="right-hand.video.other",
        priority=100,
    )
    context = RoutingContext(
        tenant_id="t",
        user_id="u",
        preferred_route_key="right-hand.video.seedance-pro",
        requirements=RoutingRequirements(duration_ms=5000),
    )
    with_router = DefaultModelRouter(
        registry=ModelRegistry(models=[with_definitions, other]), strategy="quality"
    )
    without_router = DefaultModelRouter(
        registry=ModelRegistry(
            models=[
                with_definitions.model_copy(update={"capability_definitions": []}),
                other,
            ]
        ),
        strategy="quality",
    )
    with_decision = with_router.select(context)
    without_decision = without_router.select(context)
    assert with_decision.selected is not None
    assert with_decision.selected.model == "seedance-1-0-pro"
    assert with_decision.degraded is False
    assert without_decision.selected is not None
    assert without_decision.selected.model == with_decision.selected.model
    assert without_decision.degraded == with_decision.degraded


def test_entry_rejects_ambiguous_capability_defaults() -> None:
    first = _definition_payload()
    second = _definition_payload()
    second["code"] = "other"
    with pytest.raises(ValidationError):
        ModelEntry(
            provider="p",
            model_name="m",
            capability_definitions=[first, second],
        )

    no_default = _definition_payload()
    no_default["defaultCapability"] = False
    with pytest.raises(ValidationError):
        ModelEntry(
            provider="p",
            model_name="m",
            capability_definitions=[no_default],
        )

    no_binding_default = _definition_payload()
    no_binding_default["bindings"][0]["defaultBinding"] = False
    with pytest.raises(ValidationError):
        ModelEntry(
            provider="p",
            model_name="m",
            capability_definitions=[no_binding_default],
        )

    duplicate = _definition_payload()
    duplicate["bindings"].append(dict(duplicate["bindings"][0], defaultBinding=False))
    with pytest.raises(ValidationError):
        ModelEntry(
            provider="p",
            model_name="m",
            capability_definitions=[duplicate],
        )
