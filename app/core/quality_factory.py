"""Composition root for the V2-4 layered quality runtime.

Kept at app root (next to ``media_factory``) so infrastructure adapters stay
independent of application-layer imports while the container wires both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.capabilities.media.quality.evaluators import AyaseQualityEvaluator
from app.capabilities.media.quality.fast_gate import FastGate
from app.capabilities.media.quality.gate import QualityGate
from app.capabilities.media.quality.judges import (
    DEEP_JUDGE_MODES,
    DeepJudge,
    MockCrossModalJudge,
    MockTextJudge,
    MockVLMJudge,
)
from app.core.config.settings import Settings
from app.domain.policies.safety import ContentSafetyPolicy
from app.infrastructure.quality.ayase_adapter import AyaseMetricsAdapter
from app.infrastructure.quality.judge_adapters import build_optional_judge
from app.infrastructure.quality.media_inputs import prepare_media_inputs
from app.infrastructure.quality.semantic_judge_adapters import (
    build_semantic_judge_runtime,
)
from app.infrastructure.status import DegradationTracker


@dataclass
class QualityRuntime:
    gate: QualityGate
    safety: ContentSafetyPolicy
    fast_gate: FastGate
    deep_judge: DeepJudge
    ayase_adapter: AyaseMetricsAdapter


def build_quality_runtime(
    *,
    settings: Settings,
    db: Any,
    audit: Any | None,
    backend_status: DegradationTracker,
    metrics: Any | None = None,
    embed_fn: Callable[[str], list[float]] | None = None,
    failure_mode_library: Any | None = None,
    policy_engine: Any | None = None,
) -> QualityRuntime:
    safety = ContentSafetyPolicy()
    requested_quality = (settings.quality_backend or "rule").strip().casefold() or "rule"

    def _on_ayase_degrade(reason: str) -> None:
        backend_status.degrade(
            "quality_backend",
            requested=requested_quality,
            effective="rule",
            reason=reason,
        )
        if audit is not None:
            try:
                audit.log(
                    "quality.backend.degraded",
                    tenant_id=settings.default_tenant_id,
                    user_id=settings.default_user_id,
                    trace_id="quality-gate",
                    resource_type="backend",
                    resource_id="quality_backend",
                    status="warning",
                    detail={
                        "component": "quality_backend",
                        "requested": requested_quality,
                        "effective": "rule",
                        "reason": reason,
                    },
                )
            except Exception:
                pass

    ayase_adapter = AyaseMetricsAdapter(
        requested_quality, on_degrade=_on_ayase_degrade
    )
    backend_status.register(
        "quality_backend",
        requested=requested_quality,
        effective=ayase_adapter.effective_backend,
        degraded=ayase_adapter.degraded,
        reason=ayase_adapter.degradation_reason,
    )

    text_build = build_optional_judge(
        "text",
        settings.quality_judge,
        api_key=settings.llm_judge_api_key,
        base_url=settings.llm_judge_base_url,
    )
    vlm_build = build_optional_judge(
        "vlm",
        settings.vlm_judge,
        api_key=settings.vlm_judge_api_key,
        base_url=settings.vlm_judge_base_url,
    )
    degraded_judges: dict[str, str] = {}
    if text_build.degraded and text_build.reason:
        degraded_judges["text"] = text_build.reason
    if vlm_build.degraded and vlm_build.reason:
        degraded_judges["vlm"] = vlm_build.reason
    text_judge = text_build.judge if text_build.judge is not None else MockTextJudge()
    vlm_judge = vlm_build.judge if vlm_build.judge is not None else MockVLMJudge()
    cross_modal_judge = MockCrossModalJudge()
    semantic_runtime = build_semantic_judge_runtime(
        settings,
        fallback_text=text_judge,
        fallback_vlm=vlm_judge,
        fallback_cross=cross_modal_judge,
    )
    if semantic_runtime.requested_backend != "mock":
        text_judge = semantic_runtime.text_judge
        vlm_judge = semantic_runtime.vlm_judge
        cross_modal_judge = semantic_runtime.cross_modal_judge
        degraded_judges = dict(semantic_runtime.degraded_judges)
        backend_status.register(
            "semantic_judge",
            requested=semantic_runtime.requested_backend,
            effective=semantic_runtime.backend,
            degraded=semantic_runtime.degraded,
            reason=semantic_runtime.degradation_reason,
        )
    else:
        backend_status.register(
            "semantic_judge", requested="mock", effective="mock"
        )
    backend_status.register(
        "quality_judge",
        requested=(settings.quality_judge or "mock").strip().casefold() or "mock",
        effective=text_build.effective,
        degraded=text_build.degraded,
        reason=text_build.reason,
    )
    backend_status.register(
        "vlm_judge",
        requested=(settings.vlm_judge or "mock").strip().casefold() or "mock",
        effective=vlm_build.effective,
        degraded=vlm_build.degraded,
        reason=vlm_build.reason,
    )

    requested_mode = (settings.deep_judge_mode or "off").strip().casefold()
    mode = requested_mode if requested_mode in DEEP_JUDGE_MODES else "off"
    if requested_mode not in DEEP_JUDGE_MODES:
        backend_status.register(
            "deep_judge",
            requested=requested_mode or "unknown",
            effective="off",
            degraded=True,
            reason=f"unsupported_deep_judge_mode:{requested_mode}",
        )
    else:
        backend_status.register(
            "deep_judge", requested=mode, effective=mode, degraded=False
        )

    fast_gate = FastGate(
        ayase_adapter=ayase_adapter,
        embed_fn=embed_fn,
        safety_policy=safety,
        enabled=bool(settings.fast_gate_enabled),
    )
    def _load_judge_media(artifact_uri: str):
        return prepare_media_inputs([artifact_uri], settings)

    deep_judge = DeepJudge(
        text_judge=text_judge,
        vlm_judge=vlm_judge,
        cross_modal_judge=cross_modal_judge,
        mode=mode,
        sample_rate=settings.deep_judge_sample_rate,
        degraded_judges=degraded_judges,
        media_loader=_load_judge_media,
    )

    def _tracker_callback(component: str, reason: str) -> None:
        current = backend_status.get(component)
        backend_status.degrade(
            component,
            requested=current.requested if current else "unknown",
            effective="fast_gate" if component == "deep_judge" else "rule",
            reason=reason,
        )

    gate = QualityGate(
        db,
        settings=settings,
        evaluators=AyaseQualityEvaluator(),
        fast_gate=fast_gate,
        deep_judge=deep_judge,
        safety=safety,
        metrics=metrics,
        audit=audit,
        degrade_callback=_tracker_callback,
        failure_mode_library=failure_mode_library,
        policy_engine=policy_engine,
    )
    return QualityRuntime(
        gate=gate,
        safety=safety,
        fast_gate=fast_gate,
        deep_judge=deep_judge,
        ayase_adapter=ayase_adapter,
    )


__all__ = ["QualityRuntime", "build_quality_runtime"]
