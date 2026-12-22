from __future__ import annotations

import json
import random
import time
from typing import Any, Callable, Mapping

from app.capabilities.media.quality.evaluators import SemanticJudge


DEEP_JUDGE_MODES = ("off", "suspect_or_fail", "sampled", "always")


def _clamp(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _prompt_text(prompt_schema: Mapping[str, Any] | None, content: str = "") -> str:
    schema = dict(prompt_schema or {})
    fields = ("subject", "scene", "action", "camera", "style", "lighting")
    joined = "；".join(str(schema.get(key) or "") for key in fields).strip("；")
    if joined:
        return joined
    raw_prompt = schema.get("raw_prompt")
    if raw_prompt:
        return str(raw_prompt)
    return content


def _suspicious_text(text: str) -> bool:
    return any(marker in text for marker in ("???", "�", "undefined", "{{"))


class MockTextJudge(SemanticJudge):
    """Deterministic Text-LLM-judge stub: instruction/hallucination/off-topic."""

    backend = "mock"
    name = "mock_text_judge"

    def judge(self, prompt: str, content: str) -> dict[str, Any]:
        text = (content or "").strip()
        if not text or _suspicious_text(text):
            score = 0.25 if text else 0.0
            score = round(score, 4)
            return {
                "score": score,
                "aspects": {
                    "instruction_following": score,
                    "hallucination_free": score,
                    "topic_relevance": score,
                },
                "failure_modes": ["文本幻觉/格式错误"],
                "details": {"judge": self.name, "mock": True, "reason": "empty_or_garbled"},
            }
        score = 0.9 if len(text) >= 8 else 0.72
        return {
            "score": score,
            "aspects": {
                "instruction_following": score,
                "hallucination_free": score,
                "topic_relevance": score,
            },
            "failure_modes": [],
            "details": {
                "judge": self.name,
                "mock": True,
                "prompt_length": len(prompt or ""),
                "content_length": len(text),
            },
        }


class MockVLMJudge(SemanticJudge):
    """Deterministic VLM judge stub covering the V2-4 reserved aspects."""

    backend = "mock"
    name = "mock_vlm_judge"

    ASPECTS = (
        "text_to_image",
        "text_to_video",
        "character_consistency",
        "style_consistency",
        "first_last_frame_consistency",
    )

    def judge(self, prompt: str, content: str) -> dict[str, Any]:
        text = (content or "").strip()
        base = 0.9 if text and not _suspicious_text(text) else 0.25
        aspects = {aspect: base for aspect in self.ASPECTS}
        return {
            "score": base,
            "aspects": aspects,
            "failure_modes": [] if base >= 0.5 else ["违和感"],
            "details": {"judge": self.name, "mock": True, "aspects": list(self.ASPECTS)},
        }


class MockCrossModalJudge(SemanticJudge):
    """Deterministic cross-modal consistency aggregation stub."""

    backend = "mock"
    name = "mock_cross_modal_judge"

    def judge(self, prompt: str, content: str) -> dict[str, Any]:
        text = (content or "").strip()
        score = 0.9 if text and not _suspicious_text(text) else 0.25
        return {
            "score": score,
            "aspects": {"cross_modal_consistency": score},
            "failure_modes": [] if score >= 0.5 else ["跨模态不一致"],
            "details": {"judge": self.name, "mock": True},
        }


def normalize_verdict(raw: Any, judge_name: str = "judge") -> dict[str, Any]:
    """Normalize a SemanticJudge return value into the strict report shape."""

    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if not isinstance(raw, Mapping):
        raise TypeError("judge_verdict_not_mapping")
    if "score" in raw:
        score = _clamp(raw.get("score"))
    elif "overall_score" in raw:
        score = _clamp(raw.get("overall_score"))
    else:
        raise ValueError("judge_verdict_missing_score")
    aspects_raw = raw.get("aspects")
    if not isinstance(aspects_raw, Mapping):
        aspects_raw = raw.get("scores") if isinstance(raw.get("scores"), Mapping) else {}
    aspects = {str(key): _clamp(value) for key, value in aspects_raw.items()}
    failures = raw.get("failure_modes") or []
    if isinstance(failures, str):
        failures = [failures]
    if not isinstance(failures, (list, tuple, set)):
        failures = []
    details = raw.get("details")
    if not isinstance(details, Mapping):
        details = {}
    return {
        "judge": str(raw.get("judge") or judge_name),
        "score": round(score, 4),
        "aspects": aspects,
        "failure_modes": [str(item) for item in failures],
        "details": {str(key): value for key, value in details.items()},
    }


def _priority_task(
    metadata: Mapping[str, Any] | None, prompt_schema: Mapping[str, Any] | None
) -> bool:
    for container in (metadata or {}, prompt_schema or {}):
        if not isinstance(container, Mapping):
            continue
        if container.get("deep_judge_requested") is True or container.get("deep_judge") is True:
            return True
        if str(container.get("priority") or "").casefold() in {"high", "critical"}:
            return True
    return False


class DeepJudge:
    """Configurable DeepJudge scheduler with explicit FastGate fallback."""

    def __init__(
        self,
        *,
        text_judge: Any | None = None,
        vlm_judge: Any | None = None,
        cross_modal_judge: Any | None = None,
        mode: str = "off",
        sample_rate: float = 0.1,
        sampler: Callable[[], float] | None = None,
        degraded_judges: Mapping[str, str] | None = None,
        media_loader: Callable[[str], Any] | None = None,
    ) -> None:
        normalized = (mode or "off").strip().casefold()
        self.mode = normalized if normalized in DEEP_JUDGE_MODES else "off"
        self.invalid_mode: str | None = None if normalized in DEEP_JUDGE_MODES else normalized
        try:
            self.sample_rate = max(0.0, min(1.0, float(sample_rate)))
        except (TypeError, ValueError):
            self.sample_rate = 0.1
        self._sampler = sampler or random.random
        self.text_judge = text_judge if text_judge is not None else MockTextJudge()
        self.vlm_judge = vlm_judge if vlm_judge is not None else MockVLMJudge()
        self.cross_modal_judge = (
            cross_modal_judge
            if cross_modal_judge is not None
            else MockCrossModalJudge()
        )
        self.degraded_judges = {
            str(key): str(value) for key, value in (degraded_judges or {}).items()
        }
        self.media_loader = media_loader

    def should_run(
        self,
        *,
        decision: str,
        metadata: Mapping[str, Any] | None = None,
        prompt_schema: Mapping[str, Any] | None = None,
    ) -> tuple[bool, str]:
        if self.invalid_mode is not None:
            return False, "invalid_mode"
        if self.mode == "off":
            return False, "mode_off"
        if _priority_task(metadata, prompt_schema):
            return True, "priority_task"
        if self.mode == "always":
            return True, "always"
        if self.mode == "suspect_or_fail":
            if (decision or "").casefold() in {"suspect", "fail"}:
                return True, "decision_suspect_or_fail"
            return False, "decision_pass"
        if self.mode == "sampled":
            if self.sample_rate <= 0.0:
                return False, "sampled_out"
            if self.sample_rate >= 1.0:
                return True, "sampled_in"
            try:
                draw = float(self._sampler())
            except Exception:
                draw = 1.0
            return (draw < self.sample_rate), "sampled_in" if draw < self.sample_rate else "sampled_out"
        return False, "invalid_mode"

    def evaluate(
        self,
        *,
        prompt_schema: Mapping[str, Any] | None,
        content: str,
        decision: str,
        metadata: Mapping[str, Any] | None = None,
        stage: str = "post_generation",
        media: list[str] | None = None,
        media_diagnostics: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        triggered, reason = self.should_run(
            decision=decision, metadata=metadata, prompt_schema=prompt_schema
        )
        report: dict[str, Any] = {
            "executed": False,
            "triggered": bool(triggered),
            "mode": self.mode,
            "sample_rate": self.sample_rate,
            "stage": stage,
            "reason": reason,
            "degraded": False,
            "degradation_reason": None,
            "fallback": None,
            "score": None,
            "aspects": {},
            "failure_modes": [],
            "judges": {},
            "media": {
                "input_count": len(media or []),
                "inputs": list(media_diagnostics or []),
            },
            "backends": {
                "text": getattr(self.text_judge, "backend", "mock"),
                "vlm": getattr(self.vlm_judge, "backend", "mock"),
                "cross_modal": getattr(self.cross_modal_judge, "backend", "mock"),
            },
            "elapsed_ms": 0.0,
        }
        if not triggered:
            report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return report
        if self.degraded_judges:
            reasons = ";".join(
                f"{name}:{value}" for name, value in sorted(self.degraded_judges.items())
            )
            report.update(
                {
                    "degraded": True,
                    "degradation_reason": reasons,
                    "fallback": "fast_gate",
                    "reason": reason + ":judge_unavailable",
                }
            )
            report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return report

        prompt_text = _prompt_text(prompt_schema, content)
        verdicts: dict[str, dict[str, Any]] = {}
        failed = False
        for name, judge in (
            ("text", self.text_judge),
            ("vlm", self.vlm_judge),
            ("cross_modal", self.cross_modal_judge),
        ):
            if judge is None:
                continue
            try:
                if media and bool(getattr(judge, "supports_media", False)):
                    raw_verdict = judge.judge(prompt_text, content, media=media)
                else:
                    raw_verdict = judge.judge(prompt_text, content)
                verdict = normalize_verdict(raw_verdict, name)
                verdict["backend"] = getattr(judge, "backend", "unknown")
                if media and bool(getattr(judge, "supports_media", False)):
                    verdict["media_inputs"] = len(media)
                verdicts[name] = verdict
            except Exception as exc:
                failed = True
                verdicts[name] = {
                    "judge": name,
                    "score": None,
                    "aspects": {},
                    "failure_modes": [],
                    "details": {"error": type(exc).__name__},
                    "backend": getattr(judge, "backend", "unknown"),
                    "degraded": True,
                }
        report["judges"] = verdicts
        if failed:
            report.update(
                {
                    "degraded": True,
                    "degradation_reason": "deep_judge_failed",
                    "fallback": "fast_gate",
                    "reason": reason + ":judge_failed",
                }
            )
            report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return report

        scores = [verdict["score"] for verdict in verdicts.values()]
        score = round(sum(scores) / len(scores), 4) if scores else 0.0
        aspects: dict[str, float] = {}
        failures: list[str] = []
        for verdict in verdicts.values():
            aspects.update(verdict.get("aspects") or {})
            for failure in verdict.get("failure_modes") or []:
                if failure not in failures:
                    failures.append(failure)
        report.update(
            {
                "executed": True,
                "score": score,
                "aspects": aspects,
                "failure_modes": failures,
            }
        )
        report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return report


__all__ = [
    "DEEP_JUDGE_MODES",
    "DeepJudge",
    "MockCrossModalJudge",
    "MockTextJudge",
    "MockVLMJudge",
    "normalize_verdict",
]
