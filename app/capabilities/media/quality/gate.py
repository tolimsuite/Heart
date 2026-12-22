from __future__ import annotations

import json
from typing import Any

from app.domain.ids import iso_now, new_id
from app.domain.models.quality import QualityResult
from app.domain.policies.safety import ContentSafetyPolicy, SafetyResult
from app.domain.ports import DatabasePort
from app.capabilities.media.quality.evaluators import AyaseQualityEvaluator, EvaluationBundle
from app.capabilities.media.quality.failure_modes import FailureModeLibrary
from app.capabilities.media.quality.fast_gate import FastGate
from app.capabilities.media.quality.judges import DeepJudge


FAILURE_ORDER = [
    "违和感",
    "错位",
    "音画不同步",
    "穿模",
    "闪烁",
    "多余肢体",
    "字幕乱码",
    "文本幻觉/格式错误",
    "图像畸变/OCR乱码",
    "音频噪声/静音/时长不匹配",
    "跨模态不一致",
    "拆解产物低质",
    "内容安全风险",
]

CRITICAL_FAILURES = {
    "违和感",
    "错位",
    "音画不同步",
    "文本幻觉/格式错误",
    "跨模态不一致",
    "内容安全风险",
}


def _decision_for(
    failures: list[str],
    score: float,
    *,
    suspect_threshold: float = 0.65,
    pass_threshold: float | None = None,
) -> tuple[str, str]:
    if any(name in CRITICAL_FAILURES for name in failures) or len(failures) >= 2:
        return "fail", "retry_with_strengthened_constraints"
    if failures or score < suspect_threshold:
        return "suspect", "manual_review"
    if pass_threshold is not None and score < pass_threshold:
        return "suspect", "manual_review"
    return "pass", "none"


def _merge_failures(*groups: Any) -> list[str]:
    seen: set[str] = set()
    extras: list[str] = []
    for group in groups:
        for item in group or []:
            name = str(item)
            if name not in seen:
                seen.add(name)
                extras.append(name)
    ordered = [name for name in FAILURE_ORDER if name in seen]
    ordered.extend(name for name in extras if name not in FAILURE_ORDER)
    return ordered


class QualityGate:
    """Unified multimodal gate facade: FastGate always, DeepJudge optionally."""

    def __init__(
        self,
        db: DatabasePort | None = None,
        *,
        settings: Any | None = None,
        evaluators: AyaseQualityEvaluator | None = None,
        fast_gate: FastGate | None = None,
        deep_judge: DeepJudge | None = None,
        safety: ContentSafetyPolicy | None = None,
        metrics: Any | None = None,
        audit: Any | None = None,
        degrade_callback: Any | None = None,
        failure_mode_library: FailureModeLibrary | None = None,
        policy_engine: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.policy_engine = policy_engine
        self.evaluators = evaluators or AyaseQualityEvaluator()
        self.safety = safety or ContentSafetyPolicy()
        self.failure_mode_library = (
            failure_mode_library or FailureModeLibrary.builtin()
        )
        self.metrics = metrics
        self.audit = audit
        self.degrade_callback = degrade_callback
        if fast_gate is None:
            enabled = True
            if settings is not None:
                enabled = bool(getattr(settings, "fast_gate_enabled", True))
            fast_gate = FastGate(enabled=enabled, safety_policy=self.safety)
        self.fast_gate = fast_gate
        if deep_judge is None:
            mode = getattr(settings, "deep_judge_mode", "off") if settings else "off"
            rate = (
                getattr(settings, "deep_judge_sample_rate", 0.1)
                if settings
                else 0.1
            )
            deep_judge = DeepJudge(mode=mode, sample_rate=rate)
        self.deep_judge = deep_judge
        self._logged_degradations: set[str] = set()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _schema(prompt_schema: Any) -> dict[str, Any]:
        if hasattr(prompt_schema, "model_dump"):
            return prompt_schema.model_dump()
        return dict(prompt_schema or {})

    @staticmethod
    def _bundle_details(bundle: EvaluationBundle) -> dict[str, Any]:
        return {
            "evaluators": [result.model_dump() for result in bundle.evaluator_results],
            "modality_scores": bundle.modality_scores,
            "cross_modal_scores": bundle.cross_modal_scores,
        }

    @staticmethod
    def _context(context: dict[str, Any] | None) -> dict[str, Any]:
        return dict(context or {})

    def _policy_thresholds(self, context: dict[str, Any]) -> dict[str, Any]:
        suspect_threshold = 0.65
        pass_threshold: float | None = None
        engine = getattr(self, "policy_engine", None)
        if engine is not None:
            try:
                policy: Any | None = None
                if hasattr(engine, "get_policy"):
                    policy = engine.get_policy("quality", context.get("tenant_id"))
                    config = policy.get("config") or {}
                else:
                    config = engine.get_effective_config("quality", context.get("tenant_id")) or {}
                candidate_suspect = float(config.get("quality_suspect_threshold", suspect_threshold))
                if 0.0 <= candidate_suspect <= 1.0:
                    suspect_threshold = candidate_suspect
                # quality_pass_threshold only takes effect for an explicitly activated
                # tenant/global DB policy; legacy file/builtin defaults keep the old
                # pass boundary (avoid a breaking tightening on upgrade).
                if policy is not None and policy.get("source") in {"tenant_db", "global_db"}:
                    candidate_pass = float(config.get("quality_pass_threshold", suspect_threshold))
                    if suspect_threshold <= candidate_pass <= 1.0:
                        pass_threshold = candidate_pass
            except Exception:
                pass
        return {"suspect_threshold": suspect_threshold, "pass_threshold": pass_threshold}

    def _failure_resolution(
        self, failures: list[str], fallback_action: str
    ) -> dict[str, Any]:
        try:
            resolution = self.failure_mode_library.resolve(failures)
        except Exception:
            resolution = {
                "retry_action": fallback_action,
                "retryable": False,
                "failure_modes": list(failures),
                "matched": [],
                "source": "builtin",
                "degraded": False,
                "degradation_reason": None,
            }
        if not failures:
            resolution["retry_action"] = fallback_action
        return resolution

    def _record_quality(self, decision: str, stage: str) -> None:
        if self.metrics is not None:
            try:
                self.metrics.record_quality(decision, stage)
            except Exception:
                pass

    def _notify_degrade(self, component: str, reason: str) -> None:
        if self.degrade_callback is None or not reason:
            return
        try:
            self.degrade_callback(component, reason)
        except Exception:
            pass

    def _audit_degradation_once(
        self,
        component: str,
        reason: str | None,
        context: dict[str, Any],
        *,
        stage: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if self.audit is None or not reason:
            return
        key = f"{component}:{reason}"
        if key in self._logged_degradations:
            return
        self._logged_degradations.add(key)
        try:
            self.audit.log(
                "quality.backend.degraded",
                tenant_id=str(context.get("tenant_id") or "unknown"),
                user_id=str(context.get("user_id") or "system"),
                trace_id=str(context.get("trace_id") or "quality-gate"),
                resource_type="quality_evaluation",
                resource_id=context.get("task_id"),
                status="warning",
                detail={
                    "component": component,
                    "reason": str(reason)[:200],
                    "stage": stage,
                    "fallback": "fast_gate" if component == "deep_judge" else "rule",
                    **(extra or {}),
                },
            )
        except Exception:
            pass

    def _scan_safety(
        self, text: str, *, stage: str, context: dict[str, Any]
    ) -> SafetyResult:
        try:
            result = self.safety.check(text or "", stage=stage)
        except Exception as exc:
            # Rule safety is local and deterministic; an unexpected error must not
            # break the main response.  Mark the result as degraded explicitly.
            result = SafetyResult(
                stage=stage,
                decision="allow",
                allowed=True,
                blocked=False,
                categories=[],
                backend="rule",
                degraded=True,
            )
            self._audit_degradation_once(
                "safety",
                f"safety_error:{type(exc).__name__}",
                context,
                stage=stage,
            )
        if self.metrics is not None:
            try:
                self.metrics.record_safety(
                    blocked=result.blocked, categories=result.categories
                )
                if result.pii_types:
                    self.metrics.record_pii(result.pii_types)
            except Exception:
                pass
        if self.audit is not None and (result.blocked or result.categories):
            try:
                self.audit.log(
                    "safety.blocked" if result.blocked else "safety.flagged",
                    tenant_id=str(context.get("tenant_id") or "unknown"),
                    user_id=str(context.get("user_id") or "system"),
                    trace_id=str(context.get("trace_id") or "quality-gate"),
                    resource_type="quality_evaluation",
                    resource_id=context.get("task_id"),
                    status="warning",
                    detail={
                        "stage": stage,
                        "decision": result.decision,
                        "categories": list(result.categories),
                        "findings": dict(result.findings),
                        "pii_types": list(result.pii_types),
                        "backend": result.backend,
                        "degraded": result.degraded,
                        "text_length": len(text or ""),
                    },
                )
            except Exception:
                pass
        return result

    def _run_deep_judge(
        self,
        *,
        prompt_schema: dict[str, Any],
        content: str,
        decision: str,
        metadata: dict[str, Any] | None,
        context: dict[str, Any],
        stage: str,
        media: list[str] | None = None,
        media_diagnostics: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        judge = self.deep_judge
        if judge is None:
            return {
                "executed": False,
                "triggered": False,
                "mode": "off",
                "reason": "deep_judge_not_configured",
                "degraded": False,
                "failure_modes": [],
            }
        try:
            report = judge.evaluate(
                prompt_schema=prompt_schema,
                content=content,
                decision=decision,
                metadata=metadata or {},
                stage=stage,
                media=media,
                media_diagnostics=media_diagnostics,
            )
        except Exception as exc:
            report = {
                "executed": False,
                "triggered": True,
                "mode": getattr(judge, "mode", "unknown"),
                "reason": "deep_judge_exception",
                "degraded": True,
                "degradation_reason": f"deep_judge_error:{type(exc).__name__}",
                "fallback": "fast_gate",
                "failure_modes": [],
                "score": None,
            }
        if report.get("degraded"):
            self._audit_degradation_once(
                "deep_judge",
                str(report.get("degradation_reason") or "deep_judge_unavailable"),
                context,
                stage=stage,
                extra={"mode": report.get("mode")},
            )
            self._notify_degrade(
                "deep_judge",
                str(report.get("degradation_reason") or "deep_judge_unavailable"),
            )
        if self.metrics is not None:
            try:
                if report.get("executed"):
                    self.metrics.incr("deep_judge.executed")
                if report.get("degraded"):
                    self.metrics.incr("deep_judge.degraded")
            except Exception:
                pass
        return report

    def _fast_report_degradation(
        self, report: dict[str, Any], context: dict[str, Any], *, stage: str
    ) -> None:
        if report.get("degraded"):
            self._audit_degradation_once(
                "quality_backend",
                str(report.get("degradation_reason") or "quality_backend_degraded"),
                context,
                stage=stage,
                extra={
                    "requested_backend": report.get("requested_backend"),
                    "effective_backend": report.get("backend"),
                },
            )
            self._notify_degrade(
                "quality_backend",
                str(report.get("degradation_reason") or "quality_backend_degraded"),
            )

    # ------------------------------------------------------------------
    # Public gate entry points
    # ------------------------------------------------------------------
    def precheck(
        self, prompt_schema: Any, context: dict[str, Any] | None = None
    ) -> QualityResult:
        schema = self._schema(prompt_schema)
        ctx = self._context(context)
        bundle = self.evaluators.precheck(schema)
        failures = _merge_failures(bundle.failure_modes)
        safety_text = " ".join(
            str(schema.get(key) or "")
            for key in (
                "raw_prompt",
                "subject",
                "scene",
                "action",
                "camera",
                "style",
                "lighting",
            )
        )
        safety = self._scan_safety(safety_text, stage="input", context=ctx)
        fast_report = self.fast_gate.precheck(schema, safety_result=safety)
        failures = _merge_failures(failures, fast_report.get("failure_modes"))
        self._fast_report_degradation(fast_report, ctx, stage="pre_generation")
        decision, retry_action = _decision_for(failures, bundle.overall_score, **self._policy_thresholds(ctx))
        resolution = self._failure_resolution(failures, retry_action)
        if failures:
            retry_action = str(resolution.get("retry_action") or retry_action)
        details = {
            "stage": "pre_generation",
            "evaluation": self._bundle_details(bundle),
            "fast_gate": fast_report,
            "failure_mode_resolution": resolution,
            "safety": safety.as_dict(),
            "degraded": bool(
                fast_report.get("degraded") or safety.degraded
            ),
        }
        self._record_quality(decision, "pre_generation")
        return QualityResult(
            quality_score=bundle.overall_score,
            overall_score=bundle.overall_score,
            modality_scores=bundle.modality_scores,
            cross_modal_scores=bundle.cross_modal_scores,
            failure_modes=failures,
            decision=decision,
            retry_action=retry_action,
            human_review_required=decision != "pass",
            details=details,
        )

    def evaluate(
        self,
        *,
        provider_response: Any,
        prompt_schema: Any,
        profile: Any,
        context: dict[str, Any] | None = None,
    ) -> QualityResult:
        metadata = getattr(provider_response, "metadata", {}) or {}
        schema = self._schema(prompt_schema)
        ctx = self._context(context)
        content = str(getattr(provider_response, "content", ""))
        bundle = self.evaluators.evaluate_generation(
            provider_metadata=metadata,
            prompt_schema=schema,
            content=content,
        )
        failures = _merge_failures(bundle.failure_modes)
        forced_modes = metadata.get("forced_failure_modes")
        if isinstance(forced_modes, list):
            failures = _merge_failures(failures, [str(mode) for mode in forced_modes])
        elif metadata.get("simulation_mode") == "quality_fail":
            failures = _merge_failures(failures, FAILURE_ORDER)

        safety = self._scan_safety(content, stage="output", context=ctx)
        fast_report = self.fast_gate.evaluate_generation(
            provider_metadata=metadata,
            prompt_schema=schema,
            content=content,
            provider=getattr(provider_response, "provider", None),
            safety_result=safety,
        )
        failures = _merge_failures(failures, fast_report.get("failure_modes"))
        self._fast_report_degradation(fast_report, ctx, stage="post_generation")
        decision, retry_action = _decision_for(failures, bundle.overall_score, **self._policy_thresholds(ctx))

        media_inputs: list[str] = []
        media_diagnostics: list[dict[str, Any]] = []
        artifact_uri = getattr(provider_response, "artifact_uri", None)
        media_loader = getattr(self.deep_judge, "media_loader", None)
        if isinstance(artifact_uri, str) and artifact_uri and callable(media_loader):
            try:
                prepared = media_loader(artifact_uri)
                if isinstance(prepared, tuple) and len(prepared) == 2:
                    media_inputs = list(prepared[0] or [])
                    media_diagnostics = list(prepared[1] or [])
            except Exception as exc:
                media_diagnostics = [
                    {"available": False, "reason": f"media_loader_error:{type(exc).__name__}"}
                ]
        deep_report = self._run_deep_judge(
            prompt_schema=schema,
            content=content,
            decision=decision,
            metadata=metadata,
            context=ctx,
            stage="post_generation",
            media=media_inputs,
            media_diagnostics=media_diagnostics,
        )
        if deep_report.get("executed") and not deep_report.get("degraded"):
            failures = _merge_failures(failures, deep_report.get("failure_modes"))
            decision, retry_action = _decision_for(failures, bundle.overall_score, **self._policy_thresholds(ctx))

        retry_policy = getattr(profile, "retry_policy", None)
        if retry_policy is None and isinstance(profile, dict):
            retry_policy = profile.get("retry_policy")
        resolution = self._failure_resolution(failures, retry_action)
        if failures:
            retry_action = str(resolution.get("retry_action") or retry_action)
        details = {
            "stage": "post_generation",
            "evaluation": self._bundle_details(bundle),
            "retry_policy": retry_policy or {},
            "failure_mode_resolution": resolution,
            "provider": getattr(provider_response, "provider", None),
            "model_version": getattr(provider_response, "model_version", None),
            "fast_gate": fast_report,
            "deep_judge": deep_report,
            "safety": safety.as_dict(),
            "degraded": bool(
                fast_report.get("degraded")
                or deep_report.get("degraded")
                or safety.degraded
            ),
        }
        self._record_quality(decision, "post_generation")
        return QualityResult(
            quality_score=bundle.overall_score,
            overall_score=bundle.overall_score,
            modality_scores=bundle.modality_scores,
            cross_modal_scores=bundle.cross_modal_scores,
            failure_modes=failures,
            decision=decision,
            retry_action=retry_action,
            human_review_required=decision != "pass",
            details=details,
        )

    def evaluate_decomposition(
        self,
        *,
        text: str,
        metadata: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
    ) -> QualityResult:
        data = dict(metadata or {})
        ctx = self._context(context)
        for key in ("tenant_id", "user_id", "trace_id", "task_id"):
            if key not in ctx and data.get(key) is not None:
                ctx[key] = data.get(key)
        bundle = self.evaluators.evaluate_decomposition(text=text, metadata=data)
        failures = _merge_failures(bundle.failure_modes)
        safety = self._scan_safety(text, stage="pre_memory_write", context=ctx)
        fast_report = self.fast_gate.evaluate_decomposition(
            text=text,
            metadata=data,
            safety_result=safety,
        )
        failures = _merge_failures(failures, fast_report.get("failure_modes"))
        self._fast_report_degradation(
            fast_report, ctx, stage="pre_memory_write"
        )
        decision, retry_action = _decision_for(failures, bundle.overall_score, **self._policy_thresholds(ctx))
        deep_report = self._run_deep_judge(
            prompt_schema={"raw_prompt": text},
            content=text,
            decision=decision,
            metadata=data,
            context=ctx,
            stage="pre_memory_write",
        )
        if deep_report.get("executed") and not deep_report.get("degraded"):
            failures = _merge_failures(failures, deep_report.get("failure_modes"))
            decision, retry_action = _decision_for(failures, bundle.overall_score, **self._policy_thresholds(ctx))
        resolution = self._failure_resolution(failures, retry_action)
        if failures:
            retry_action = str(resolution.get("retry_action") or retry_action)
        details = {
            "stage": "pre_memory_write",
            "evaluation": self._bundle_details(bundle),
            "fast_gate": fast_report,
            "deep_judge": deep_report,
            "failure_mode_resolution": resolution,
            "safety": safety.as_dict(),
            "degraded": bool(
                fast_report.get("degraded")
                or deep_report.get("degraded")
                or safety.degraded
            ),
        }
        self._record_quality(decision, "pre_memory_write")
        return QualityResult(
            quality_score=bundle.overall_score,
            overall_score=bundle.overall_score,
            modality_scores=bundle.modality_scores,
            cross_modal_scores=bundle.cross_modal_scores,
            failure_modes=failures,
            decision=decision,
            retry_action=retry_action,
            human_review_required=decision != "pass",
            details=details,
        )

    def persist(
        self,
        *,
        tenant_id: str,
        task_id: str,
        target_type: str,
        target_id: str | None,
        result: QualityResult,
    ) -> str:
        if self.db is None:
            raise RuntimeError("QualityGate was created without a database")
        evaluation_id = new_id("quality")
        self.db.execute(
            """
            INSERT INTO quality_evaluation
              (id, tenant_id, task_id, target_type, target_id, quality_score,
               overall_score, modality_scores_json, cross_modal_scores_json,
               failure_modes_json, decision, retry_action, human_review_required,
               details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evaluation_id,
                tenant_id,
                task_id,
                target_type,
                target_id,
                result.quality_score,
                result.overall_score,
                json.dumps(result.modality_scores, ensure_ascii=False),
                json.dumps(result.cross_modal_scores, ensure_ascii=False),
                json.dumps(result.failure_modes, ensure_ascii=False),
                result.decision,
                result.retry_action,
                1 if result.human_review_required else 0,
                json.dumps(result.details, ensure_ascii=False, default=str),
                iso_now(),
            ),
        )
        return evaluation_id
