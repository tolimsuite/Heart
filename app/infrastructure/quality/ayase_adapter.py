"""Lazy, optional Ayase-style metric adapter (V2-4).

The adapter never imports the optional metric package at module import time.
Three modes are supported:

- `rule`: the deterministic built-in rule metric groups (local default).
- `ayase_builtin`: the built-in Ayase-compatible metric groups computed
  in-process from supplied quality metrics with explicit `builtin_ayase`
  source; no external package or network dependency.
- `ayase`: requests an optional external `ayase`/`ayase_metrics` package;
  when it is not installed (or fails at runtime) the adapter falls back to
  the existing rule metric computation and reports an explicit degraded flag.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import time
from typing import Any, Callable, Mapping

from pydantic import BaseModel, Field


AYASE_MODULES: tuple[str, ...] = ("ayase", "ayase_metrics")
AYASE_BUILTIN_BACKEND = "ayase_builtin"
AYASE_BUILTIN_SOURCE = "builtin_ayase"


def _clamp(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _metric(metrics: Mapping[str, Any], key: str, default: float) -> float:
    return _clamp(metrics.get(key, default), default)


class AyaseMetricReport(BaseModel):
    requested_backend: str = "rule"
    backend: str = "rule"
    degraded: bool = False
    degradation_reason: str | None = None
    visual: dict[str, float] = Field(default_factory=dict)
    temporal: dict[str, float] = Field(default_factory=dict)
    audio: dict[str, float] = Field(default_factory=dict)
    safety: dict[str, float] = Field(default_factory=dict)
    metric_count: int = 0
    elapsed_ms: float = 0.0
    source: str = "rule"

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump()


def rule_metric_groups(metrics: Mapping[str, Any] | None) -> dict[str, dict[str, float]]:
    """Build Ayase-shaped rule metric groups from existing quality_metrics."""

    payload = dict(metrics or {})
    nested = payload.get("quality_metrics")
    if isinstance(nested, Mapping):
        payload = dict(nested)
    visual = {
        "clarity": _metric(payload, "clarity", _metric(payload, "blur", 0.95)),
        "sharpness": _metric(
            payload, "sharpness", _metric(payload, "clarity", _metric(payload, "blur", 0.95))
        ),
        "blur": _metric(payload, "blur", 0.95),
        "black_frame": _metric(payload, "black_frame", 0.95),
        "freeze": _metric(payload, "freeze", 0.95),
        "artifact": _metric(payload, "artifact", 0.95),
    }
    temporal = {
        "frame_consistency": _metric(
            payload,
            "frame_consistency",
            _metric(payload, "temporal_consistency", 0.95),
        ),
        "flicker": _metric(payload, "flicker", 0.95),
        "continuity": _metric(payload, "continuity", _metric(payload, "alignment", 0.95)),
        "av_sync": _metric(payload, "av_sync", 0.95),
    }
    audio = {
        "silence": _metric(payload, "silence", 0.95),
        "clipping": _metric(payload, "clipping", 0.95),
        "loudness": _metric(payload, "loudness", _metric(payload, "loudness_match", 0.95)),
        "duration_align": _metric(
            payload, "duration_align", _metric(payload, "duration_match", 0.95)
        ),
        "asr_confidence": _metric(payload, "asr_confidence", 0.95),
    }
    safety_default = 1.0 - _metric(payload, "safety", 0.95)
    safety = {
        "nsfw": _metric(payload, "nsfw", 0.0),
        "sensitive": _metric(payload, "sensitive", safety_default),
        "toxicity": _metric(payload, "toxicity", 0.0),
    }
    return {
        "visual": visual,
        "temporal": temporal,
        "audio": audio,
        "safety": safety,
    }


def builtin_ayase_metric_groups(
    metrics: Mapping[str, Any] | None,
) -> dict[str, dict[str, float]]:
    """Compute Ayase-shaped metric groups in-process from quality_metrics.

    The implementation reuses the deterministic rule metric definitions
    (visual/temporal/audio/safety) and is explicitly labelled as
    ``builtin_ayase`` so `/health` and quality gate details never claim an
    external Ayase package or service was used.
    """

    return rule_metric_groups(metrics)


def _has_optional_module() -> str | None:
    for name in AYASE_MODULES:
        if name in sys.modules:
            return name
        try:
            if importlib.util.find_spec(name) is not None:
                return name
        except (ImportError, ValueError):
            continue
    return None


def _merge_groups(
    fallback: dict[str, dict[str, float]], payload: Any
) -> dict[str, dict[str, float]]:
    """Accept either grouped Ayase output or a flat numeric mapping."""

    if not isinstance(payload, Mapping):
        return fallback
    groups = {group: dict(values) for group, values in fallback.items()}
    grouped = False
    for group in ("visual", "temporal", "audio", "safety"):
        value = payload.get(group)
        if isinstance(value, Mapping):
            grouped = True
            for key, item in value.items():
                groups[group][str(key)] = _clamp(item, groups[group].get(str(key), 0.0))
    if grouped:
        return groups
    flat = {str(key): value for key, value in payload.items() if isinstance(value, (int, float))}
    for group, values in groups.items():
        for key in list(values):
            if key in flat:
                values[key] = _clamp(flat[key], values[key])
    return groups


class AyaseMetricsAdapter:
    """Ayase-style visual/temporal/audio/safety base metrics adapter."""

    def __init__(
        self,
        requested_backend: str = "rule",
        *,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        normalized = (requested_backend or "rule").strip().casefold()
        self.requested_backend = normalized or "rule"
        self.on_degrade = on_degrade
        self.effective_backend = "rule"
        self.degraded = False
        self.degradation_reason: str | None = None
        self._notified = False
        self._module_name: str | None = None
        if self.requested_backend == "rule":
            return
        if self.requested_backend == AYASE_BUILTIN_BACKEND:
            self.effective_backend = AYASE_BUILTIN_BACKEND
            return
        if self.requested_backend != "ayase":
            self.degraded = True
            self.degradation_reason = (
                f"unsupported_quality_backend:{self.requested_backend}"
            )
            return
        self._module_name = _has_optional_module()
        if self._module_name is None:
            self.degraded = True
            self.degradation_reason = "missing_dependency:ayase"
        else:
            self.effective_backend = "ayase"

    @property
    def status_reason(self) -> str | None:
        return self.degradation_reason

    def _notify(self, reason: str) -> None:
        self.degraded = True
        self.effective_backend = "rule"
        self.degradation_reason = reason
        if self.on_degrade is not None and not self._notified:
            self._notified = True
            self.on_degrade(reason)

    def analyze(
        self,
        metrics: Mapping[str, Any] | None = None,
        *,
        text: str = "",
    ) -> AyaseMetricReport:
        started = time.perf_counter()
        groups = (
            builtin_ayase_metric_groups(metrics)
            if self.requested_backend == AYASE_BUILTIN_BACKEND
            else rule_metric_groups(metrics)
        )
        if self.requested_backend == "rule":
            return self._report(groups, backend="rule", source="rule", started=started)
        if self.requested_backend == AYASE_BUILTIN_BACKEND:
            return self._report(
                groups,
                backend=AYASE_BUILTIN_BACKEND,
                source=AYASE_BUILTIN_SOURCE,
                started=started,
            )
        if self.degraded and self.effective_backend != "ayase":
            return self._report(
                groups,
                backend="rule",
                source="rule",
                started=started,
                degraded=True,
                reason=self.degradation_reason,
            )
        try:
            module = importlib.import_module(str(self._module_name))
            fn = getattr(module, "analyze", None) or getattr(
                module, "compute_metrics", None
            )
            if not callable(fn):
                raise TypeError("ayase_analyze_interface_missing")
            raw = fn(dict(metrics or {}))
            if hasattr(raw, "model_dump"):
                raw = raw.model_dump()
            if not isinstance(raw, Mapping):
                raise TypeError("ayase_result_not_mapping")
            merged = _merge_groups(groups, raw)
        except Exception as exc:
            reason = f"ayase_error:{type(exc).__name__}"
            if str(exc).startswith("ayase_"):
                reason = f"ayase_error:{exc}"
            self._notify(reason)
            return self._report(
                groups,
                backend="rule",
                source="rule",
                started=started,
                degraded=True,
                reason=reason,
            )
        return self._report(
            merged,
            backend="ayase",
            source="ayase",
            started=started,
        )

    def _report(
        self,
        groups: dict[str, dict[str, float]],
        *,
        backend: str,
        source: str,
        started: float,
        degraded: bool | None = None,
        reason: str | None = None,
    ) -> AyaseMetricReport:
        is_degraded = self.degraded if degraded is None else degraded
        metric_count = sum(len(values) for values in groups.values())
        return AyaseMetricReport(
            requested_backend=self.requested_backend,
            backend=backend,
            degraded=bool(is_degraded),
            degradation_reason=reason if is_degraded else None,
            visual=groups["visual"],
            temporal=groups["temporal"],
            audio=groups["audio"],
            safety=groups["safety"],
            metric_count=metric_count,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
            source=source,
        )

    def evaluate(
        self, metrics: Mapping[str, Any] | None = None, *, text: str = ""
    ) -> AyaseMetricReport:
        """Alias kept for callers that speak in terms of an evaluator."""

        return self.analyze(metrics, text=text)

    compute_metrics = evaluate


__all__ = [
    "AYASE_BUILTIN_BACKEND",
    "AYASE_BUILTIN_SOURCE",
    "AYASE_MODULES",
    "AyaseMetricReport",
    "AyaseMetricsAdapter",
    "builtin_ayase_metric_groups",
    "rule_metric_groups",
]
