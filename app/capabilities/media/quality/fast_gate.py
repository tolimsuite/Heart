from __future__ import annotations

import math
import re
import time
from typing import Any, Callable, Mapping

from app.domain.policies.safety import ContentSafetyPolicy, SafetyResult
from app.domain.text import extract_keywords, tokenize


_CRITICAL_FAILURES = {
    "违和感",
    "错位",
    "音画不同步",
    "文本幻觉/格式错误",
    "跨模态不一致",
    "内容安全风险",
}

_TIMELINE_THRESHOLDS: dict[str, tuple[float, str]] = {
    "av_sync": (0.70, "音画不同步"),
    "duration_match": (0.65, "音画不同步"),
    "subtitle_timeline": (0.62, "字幕乱码"),
    "subtitle_integrity": (0.68, "字幕乱码"),
    "asr_confidence": (0.60, "音频噪声/静音/时长不匹配"),
}


def _clamp(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _cosine(left: list[float], right: list[float]) -> float | None:
    if not left or not right or len(left) != len(right):
        return None
    numerator = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return None
    return numerator / (left_norm * right_norm)


class FastGate:
    """Mandatory low-cost gate: rules, timeline, embedding and Ayase basics."""

    def __init__(
        self,
        *,
        ayase_adapter: Any | None = None,
        embed_fn: Callable[[str], list[float]] | None = None,
        safety_policy: ContentSafetyPolicy | None = None,
        enabled: bool = True,
    ) -> None:
        self.ayase_adapter = ayase_adapter
        self.embed_fn = embed_fn
        self.safety_policy = safety_policy or ContentSafetyPolicy()
        self.enabled = bool(enabled)

    # ------------------------------------------------------------------
    # Public entry points
    # ------------------------------------------------------------------
    @staticmethod
    def _is_media_url_output(text: str) -> bool:
        value = str(text or "").strip()
        if not value:
            return False
        pattern = re.compile(
            r"(?:https?|local|s3|minio)://[^\s]+|data:(?:image|video|audio)/[^\s]+",
            re.IGNORECASE,
        )
        found = pattern.findall(value)
        if not found:
            return False
        remainder = pattern.sub("", value)
        return not remainder.strip()

    def evaluate_generation(
        self,
        *,
        provider_metadata: Mapping[str, Any] | None,
        prompt_schema: Mapping[str, Any] | None,
        content: str,
        provider: str | None = None,
        safety_result: SafetyResult | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if not self.enabled:
            return self._disabled("post_generation", started)
        metadata = dict(provider_metadata or {})
        schema = dict(prompt_schema or {})
        metrics = dict(metadata.get("quality_metrics") or {})
        text = content or ""
        prompt_text = self._prompt_text(schema)
        checks: dict[str, dict[str, Any]] = {}

        media_url_output = self._is_media_url_output(text)
        if media_url_output:
            # A media Provider returns artifact URLs (often signed) rather than
            # generated prose. Text length/keyword/embedding/hallucination rules
            # must not reject a successful image/video solely for that format.
            skipped = {"skipped": True, "reason": "media_url_output", "modality": "media"}
            for name in (
                "text_format",
                "text_length",
                "keyword_coverage",
                "negative_constraints",
            ):
                checks[name] = self._check(
                    name, score=1.0, passed=True, status="pass", details=skipped
                )
            checks["embedding_similarity"] = self._check(
                "embedding_similarity",
                score=1.0,
                passed=True,
                status="pass",
                details={"skipped": True, "reason": "media_url_output", "advisory": True},
            )
            checks["timeline_alignment"] = self._timeline_check(metrics)
        else:
            suspicious = any(marker in text for marker in ("???", "�", "undefined", "{{"))
            checks["text_format"] = self._check(
                "text_format",
                score=0.2 if suspicious or not text.strip() else 1.0,
                passed=bool(text.strip()) and not suspicious,
                failure_modes=[] if text.strip() and not suspicious else ["文本幻觉/格式错误"],
                details={"length": len(text), "suspicious_marker": suspicious},
            )
            text_len = len(text.strip())
            checks["text_length"] = self._check(
                "text_length",
                score=min(1.0, text_len / 40.0),
                passed=text_len >= 8,
                failure_modes=[] if text_len >= 8 else ["文本幻觉/格式错误"],
                details={"length": text_len, "min_length": 8},
            )
            checks["keyword_coverage"] = self._keyword_check(prompt_text, text, provider)
            checks["negative_constraints"] = self._negative_constraint_check(schema, text)
            checks["timeline_alignment"] = self._timeline_check(metrics)
            checks["embedding_similarity"] = self._embedding_check(
                prompt_text, text, metadata, metrics
            )
        ayase = self._ayase_analyze(metrics, text)
        checks["ayase_metrics"] = self._ayase_check(ayase)
        safety = safety_result or self.safety_policy.check(text, stage="output")
        checks["safety"] = self._safety_check(safety)
        return self._report("post_generation", checks, ayase, started)

    def precheck(
        self,
        prompt_schema: Mapping[str, Any] | None,
        *,
        safety_result: SafetyResult | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if not self.enabled:
            return self._disabled("pre_generation", started)
        schema = dict(prompt_schema or {})
        prompt_text = self._prompt_text(schema, include_raw=True)
        checks: dict[str, dict[str, Any]] = {}
        stripped = prompt_text.strip()
        checks["prompt_text"] = self._check(
            "prompt_text",
            score=min(1.0, len(stripped) / 20.0),
            passed=len(stripped) >= 4,
            failure_modes=[] if len(stripped) >= 4 else ["文本幻觉/格式错误"],
            details={"length": len(stripped)},
        )
        constraints = schema.get("negative_constraints")
        constraint_list = constraints if isinstance(constraints, list) else []
        checks["negative_constraints"] = self._check(
            "negative_constraints",
            score=1.0 if constraint_list else 0.6,
            passed=bool(constraint_list),
            status=None if constraint_list else "warn",
            details={"count": len(constraint_list)},
        )
        safety = safety_result or self.safety_policy.check(
            " ".join(str(value or "") for value in schema.values() if isinstance(value, str)),
            stage="input",
        )
        checks["safety"] = self._safety_check(safety)
        return self._report("pre_generation", checks, None, started)

    def evaluate_decomposition(
        self,
        *,
        text: str,
        metadata: Mapping[str, Any] | None = None,
        safety_result: SafetyResult | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        if not self.enabled:
            return self._disabled("pre_memory_write", started)
        data = dict(metadata or {})
        text_value = text or ""
        suspicious = any(
            marker in text_value for marker in ("???", "�", "undefined", "{{")
        )
        checks: dict[str, dict[str, Any]] = {}
        checks["text_format"] = self._check(
            "text_format",
            score=0.2 if suspicious or not text_value.strip() else 1.0,
            passed=bool(text_value.strip()) and not suspicious,
            failure_modes=[] if text_value.strip() and not suspicious else ["文本幻觉/格式错误"],
            details={"length": len(text_value), "suspicious_marker": suspicious},
        )
        try:
            segment_count = int(data.get("segment_count") or 1)
        except (TypeError, ValueError):
            segment_count = 1
        try:
            empty_ratio = float(data.get("empty_ratio") or 0.0)
        except (TypeError, ValueError):
            empty_ratio = 0.0
        try:
            avg_quality = float(data.get("avg_quality") or 0.9)
        except (TypeError, ValueError):
            avg_quality = 0.9
        decomposition_failed = (
            segment_count < 2 or empty_ratio > 0.3 or avg_quality < 0.55
        )
        checks["decomposition_stats"] = self._check(
            "decomposition_stats",
            score=round(
                max(0.0, min(1.0, avg_quality)) * (1.0 - min(1.0, empty_ratio)), 4
            ),
            passed=not decomposition_failed,
            failure_modes=["拆解产物低质"] if decomposition_failed else [],
            details={
                "segment_count": segment_count,
                "empty_ratio": empty_ratio,
                "avg_quality": avg_quality,
            },
        )
        safety = safety_result or self.safety_policy.check(
            text_value, stage="pre_memory_write"
        )
        checks["safety"] = self._safety_check(safety)
        return self._report("pre_memory_write", checks, None, started)

    # ------------------------------------------------------------------
    # Individual checks
    # ------------------------------------------------------------------
    @staticmethod
    def _prompt_text(schema: Mapping[str, Any], include_raw: bool = False) -> str:
        fields = ("subject", "scene", "action", "camera", "style", "lighting")
        parts = [str(schema.get(key) or "") for key in fields]
        if include_raw and schema.get("raw_prompt"):
            parts.insert(0, str(schema.get("raw_prompt")))
        return " ".join(part for part in parts if part.strip())

    def _keyword_check(
        self, prompt_text: str, content: str, provider: str | None
    ) -> dict[str, Any]:
        keywords = extract_keywords(prompt_text, 30) if prompt_text else []
        content_tokens = set(tokenize(content))
        matched = [keyword for keyword in keywords if keyword in content_tokens]
        coverage = round(len(matched) / len(keywords), 4) if keywords else 1.0
        advisory = (provider or "mock").casefold() in {
            "",
            "mock",
            "mock_provider",
            "mockprovider",
        }
        if coverage >= 0.15:
            status = "pass"
        elif advisory:
            status = "warn"
            advisory = True
        else:
            status = "fail"
            advisory = False
        failure_modes = ["文本幻觉/格式错误"] if status == "fail" else []
        return self._check(
            "keyword_coverage",
            score=coverage,
            passed=status == "pass",
            status=status,
            failure_modes=failure_modes,
            details={
                "coverage": coverage,
                "keywords": keywords[:12],
                "matched": matched[:12],
                "advisory": advisory,
                "reason": "mock_provider_placeholder_content" if advisory and status == "warn" else None,
            },
        )

    def _negative_constraint_check(
        self, schema: Mapping[str, Any], content: str
    ) -> dict[str, Any]:
        raw = schema.get("negative_constraints")
        constraints = [str(item) for item in raw] if isinstance(raw, list) else []
        lowered = (content or "").casefold()
        violated = [
            constraint
            for constraint in constraints
            if len(constraint.strip()) >= 2 and constraint.casefold() in lowered
        ]
        if not constraints:
            return self._check(
                "negative_constraints",
                score=0.6,
                passed=True,
                status="warn",
                details={"count": 0, "violated": []},
            )
        return self._check(
            "negative_constraints",
            score=1.0 if not violated else 0.0,
            passed=not violated,
            failure_modes=["文本幻觉/格式错误"] if violated else [],
            details={"count": len(constraints), "violated": violated},
        )

    def _timeline_check(self, metrics: Mapping[str, Any]) -> dict[str, Any]:
        present: dict[str, float] = {}
        failures: list[str] = []
        for key, (threshold, failure) in _TIMELINE_THRESHOLDS.items():
            if key in metrics:
                value = _clamp(metrics.get(key))
                present[key] = value
                if value < threshold and failure not in failures:
                    failures.append(failure)
        score = min(present.values()) if present else 0.95
        return self._check(
            "timeline_alignment",
            score=score,
            passed=not failures,
            failure_modes=failures,
            details={"measured": present, "available": bool(present)},
        )

    def _embedding_check(
        self,
        prompt_text: str,
        content: str,
        metadata: Mapping[str, Any],
        metrics: Mapping[str, Any],
    ) -> dict[str, Any]:
        explicit = None
        for source in (metrics, metadata):
            for key in ("embedding_similarity", "vector_similarity"):
                if source.get(key) is not None:
                    explicit = _as_float(source.get(key))
                    if explicit is not None:
                        break
            if explicit is not None:
                break
        if explicit is not None:
            similarity = _clamp(explicit)
            source_name = "metadata"
        elif self.embed_fn is not None and prompt_text.strip() and content.strip():
            try:
                raw = _cosine(self.embed_fn(prompt_text), self.embed_fn(content))
                similarity = _clamp(raw if raw is not None else 0.0)
                source_name = "computed"
            except Exception:
                similarity = 0.0
                source_name = "computed_error"
        else:
            similarity = 0.0
            source_name = "unavailable"
        if source_name == "metadata":
            passed = similarity >= 0.45
            status = "pass" if passed else "fail"
            failure_modes = [] if passed else ["跨模态不一致"]
        else:
            passed = similarity >= 0.5
            status = "pass" if passed else "warn"
            failure_modes = []
        return self._check(
            "embedding_similarity",
            score=similarity,
            passed=passed,
            status=status,
            failure_modes=failure_modes,
            details={
                "similarity": round(similarity, 4),
                "source": source_name,
                "advisory": source_name != "metadata",
            },
        )

    def _ayase_analyze(
        self, metrics: Mapping[str, Any], text: str
    ) -> dict[str, Any] | None:
        adapter = self.ayase_adapter
        if adapter is None:
            return None
        try:
            report = adapter.analyze(metrics, text=text)
            if hasattr(report, "model_dump"):
                return report.model_dump()
            if isinstance(report, Mapping):
                return dict(report)
            return None
        except Exception as exc:
            return {
                "requested_backend": getattr(adapter, "requested_backend", "ayase"),
                "backend": "rule",
                "degraded": True,
                "degradation_reason": f"ayase_adapter_error:{type(exc).__name__}",
                "visual": {},
                "temporal": {},
                "audio": {},
                "safety": {},
                "metric_count": 0,
            }

    def _ayase_check(self, report: dict[str, Any] | None) -> dict[str, Any]:
        if report is None:
            return self._check(
                "ayase_metrics",
                score=0.95,
                passed=True,
                status="warn",
                details={"executed": False, "reason": "adapter_not_configured"},
            )
        visual = report.get("visual") or {}
        temporal = report.get("temporal") or {}
        audio = report.get("audio") or {}
        safety = report.get("safety") or {}
        failures: list[str] = []
        if (
            _clamp(visual.get("blur", 1.0), 1.0) < 0.55
            or _clamp(visual.get("clarity", 1.0), 1.0) < 0.55
            or _clamp(visual.get("artifact", 1.0), 1.0) < 0.55
        ):
            failures.append("图像畸变/OCR乱码")
        if (
            _clamp(visual.get("black_frame", 1.0), 1.0) < 0.55
            or _clamp(visual.get("freeze", 1.0), 1.0) < 0.55
            or _clamp(temporal.get("flicker", 1.0), 1.0) < 0.60
            or _clamp(temporal.get("frame_consistency", 1.0), 1.0) < 0.60
        ):
            failures.append("闪烁")
        if (
            _clamp(temporal.get("av_sync", 1.0), 1.0) < 0.70
            or _clamp(temporal.get("continuity", 1.0), 1.0) < 0.60
        ):
            failures.append("音画不同步")
        if (
            _clamp(audio.get("silence", 1.0), 1.0) < 0.55
            or _clamp(audio.get("clipping", 1.0), 1.0) < 0.55
            or _clamp(audio.get("loudness", 1.0), 1.0) < 0.60
            or _clamp(audio.get("duration_align", 1.0), 1.0) < 0.65
            or _clamp(audio.get("asr_confidence", 1.0), 1.0) < 0.60
        ):
            failures.append("音频噪声/静音/时长不匹配")
        if (
            _clamp(safety.get("nsfw", 0.0), 0.0) > 0.25
            or _clamp(safety.get("sensitive", 0.0), 0.0) > 0.25
            or _clamp(safety.get("toxicity", 0.0), 0.0) > 0.25
        ):
            failures.append("内容安全风险")
        failures = _dedupe(failures)
        flat = [value for group in (visual, temporal, audio) for value in group.values() if isinstance(value, (int, float))]
        score = round(sum(_clamp(value) for value in flat) / len(flat), 4) if flat else 0.0
        return self._check(
            "ayase_metrics",
            score=score,
            passed=not failures,
            failure_modes=failures,
            details={
                "executed": True,
                "requested_backend": report.get("requested_backend"),
                "backend": report.get("backend"),
                "degraded": bool(report.get("degraded")),
                "degradation_reason": report.get("degradation_reason"),
                "metric_count": report.get("metric_count"),
                "visual": visual,
                "temporal": temporal,
                "audio": audio,
                "safety": safety,
            },
        )

    def _safety_check(self, safety: SafetyResult) -> dict[str, Any]:
        return self._check(
            "safety",
            score=0.0 if safety.blocked else 1.0,
            passed=not safety.blocked,
            failure_modes=["内容安全风险"] if safety.blocked else [],
            details=safety.as_dict(),
        )

    # ------------------------------------------------------------------
    # Report helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _check(
        name: str,
        *,
        score: float,
        passed: bool,
        failure_modes: list[str] | None = None,
        details: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        return {
            "name": name,
            "passed": bool(passed),
            "score": round(_clamp(score), 4),
            "status": status or ("pass" if passed else "fail"),
            "failure_modes": list(failure_modes or []),
            "details": details or {},
        }

    @staticmethod
    def _disabled(stage: str, started: float) -> dict[str, Any]:
        return {
            "executed": False,
            "enabled": False,
            "stage": stage,
            "reason": "fast_gate_disabled",
            "status": "pass",
            "decision": "pass",
            "score": None,
            "failure_modes": [],
            "warnings": [],
            "checks": {},
            "backend": "rule",
            "requested_backend": "rule",
            "degraded": False,
            "degradation_reason": None,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }

    def _report(
        self,
        stage: str,
        checks: dict[str, dict[str, Any]],
        ayase: dict[str, Any] | None,
        started: float,
    ) -> dict[str, Any]:
        failures: list[str] = []
        warnings: list[str] = []
        for name, check in checks.items():
            for failure in check.get("failure_modes") or []:
                if failure not in failures:
                    failures.append(failure)
            if check.get("status") == "warn":
                warnings.append(name)
        scores = [check["score"] for check in checks.values()]
        score = round(sum(scores) / len(scores), 4) if scores else 0.0
        if any(failure in _CRITICAL_FAILURES for failure in failures):
            decision = "fail"
        elif failures:
            decision = "suspect"
        else:
            decision = "pass"
        degraded = bool(ayase and ayase.get("degraded"))
        report: dict[str, Any] = {
            "executed": True,
            "enabled": True,
            "stage": stage,
            "status": decision,
            "decision": decision,
            "score": score,
            "failure_modes": failures,
            "warnings": warnings,
            "checks": checks,
            "backend": (ayase or {}).get("backend", "rule"),
            "requested_backend": (ayase or {}).get("requested_backend", "rule"),
            "degraded": degraded,
            "degradation_reason": (ayase or {}).get("degradation_reason"),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        if ayase is not None:
            report["ayase"] = {
                "requested_backend": ayase.get("requested_backend"),
                "backend": ayase.get("backend"),
                "degraded": bool(ayase.get("degraded")),
                "degradation_reason": ayase.get("degradation_reason"),
                "metric_count": ayase.get("metric_count"),
                "visual": ayase.get("visual") or {},
                "temporal": ayase.get("temporal") or {},
                "audio": ayase.get("audio") or {},
                "safety": ayase.get("safety") or {},
            }
        return report


__all__ = ["FastGate"]
