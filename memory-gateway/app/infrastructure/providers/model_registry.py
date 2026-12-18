"""Loads the V3-2 model registry with built-in fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config.settings import Settings
from app.domain.models.model_registry import (
    ModelCapabilities,
    ModelEntry,
    ModelRegistry,
    builtin_model_registry,
)
from app.infrastructure.status import DegradationTracker, safe_reason


def resolve_model_registry_path(settings: Settings) -> Path | None:
    if settings.model_registry_path:
        return Path(settings.model_registry_path).expanduser()
    harness_dir = Path(settings.harness_dir)
    candidates = [
        harness_dir.parent / "models" / "registry.json",
        Path(settings.base_dir) / "configs" / "models" / "registry.json",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def load_model_registry(
    settings: Settings, tracker: DegradationTracker | None = None
) -> ModelRegistry:
    path = resolve_model_registry_path(settings)
    try:
        if path is None or not path.exists():
            raise FileNotFoundError("model_registry_config_missing")
        data: Any = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise TypeError("model_registry_config_not_mapping")
        payload = dict(data)
        payload["source"] = "config"
        payload["degraded"] = False
        payload["degradation_reason"] = None
        registry = ModelRegistry.model_validate(payload)
        if not registry.models:
            raise ValueError("model_registry_empty")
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
    "ModelEntry",
    "ModelRegistry",
    "load_model_registry",
    "resolve_model_registry_path",
]
