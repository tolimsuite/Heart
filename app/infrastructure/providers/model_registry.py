"""Loads the V3-2 model registry from vendor files with built-in fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.config.settings import Settings
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelCapabilityDefinition,
    ModelEntry,
    ModelFieldMapping,
    ModelProtocolBinding,
    ModelRegistry,
    builtin_model_registry,
)
from app.infrastructure.status import DegradationTracker, safe_reason


REGISTRY_GLOB = "registry*.json"


def resolve_model_registry_paths(settings: Settings) -> list[Path]:
    if settings.model_registry_path:
        explicit = Path(settings.model_registry_path).expanduser()
        if explicit.is_dir():
            return sorted(path for path in explicit.glob(REGISTRY_GLOB) if path.is_file())
        return [explicit]

    harness_dir = Path(settings.harness_dir)
    directories = [
        harness_dir.parent / "models",
        Path(settings.base_dir) / "configs" / "models",
    ]
    for directory in directories:
        if not directory.is_dir():
            continue
        paths = sorted(path for path in directory.glob(REGISTRY_GLOB) if path.is_file())
        if paths:
            return paths
    return []


def resolve_model_registry_path(settings: Settings) -> Path | None:
    paths = resolve_model_registry_paths(settings)
    return paths[0] if paths else None


def _load_registry_file(path: Path) -> ModelRegistry:
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("model_registry_config_not_mapping")
    payload = dict(data)
    payload["source"] = "config"
    payload["degraded"] = False
    payload["degradation_reason"] = None
    return ModelRegistry.model_validate(payload)


def load_model_registry(
    settings: Settings, tracker: DegradationTracker | None = None
) -> ModelRegistry:
    paths = resolve_model_registry_paths(settings)
    try:
        if not paths:
            raise FileNotFoundError("model_registry_config_missing")
        registries = [_load_registry_file(path) for path in paths]
        models = [model for registry in registries for model in registry.models]
        if not models:
            raise ValueError("model_registry_empty")
        version = registries[0].version if registries else "v1"
        registry = ModelRegistry(
            version=version,
            models=models,
            source="config",
            degraded=False,
            degradation_reason=None,
        )
    except Exception as exc:
        registry = builtin_model_registry()
        reason = f"registry_fallback:builtin:{safe_reason(exc, 'model_registry_unavailable')}"
        registry.degraded = True
        registry.degradation_reason = reason
        if tracker is not None:
            tracker.register(
                "model_registry",
                requested="config",
                effective="builtin",
                degraded=True,
                reason=reason,
            )
        return registry
    if tracker is not None:
        tracker.register(
            "model_registry", requested="config", effective="config"
        )
    return registry


__all__ = [
    "ModelCapabilities",
    "ModelCapabilityDefinition",
    "ModelEntry",
    "ModelFieldMapping",
    "ModelProtocolBinding",
    "ModelRegistry",
    "load_model_registry",
    "resolve_model_registry_path",
    "resolve_model_registry_paths",
]
