from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field


INPUT_CHITCHAT = "chitchat"
INPUT_TEST = "test"
INPUT_INVALID = "invalid"
INPUT_EPHEMERAL = "ephemeral_instruction"
INPUT_CANDIDATE = "candidate_memory"
INPUT_SYSTEM = "system_or_harness"

DECISION_ACCEPT = "accept"
DECISION_QUARANTINE = "quarantine"
DECISION_REJECT = "reject"

_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|hello|hi|hey|谢谢|感谢|thanks|ok|okay|收到|在吗|辛苦了)"
    r"[\s!！。.,，~～呀啊哦呢吧]*$",
    re.IGNORECASE,
)
_TEST_RE = re.compile(r"^(?:test|testing|测试|冒烟测试|ping)[\s!！。.,，]*$", re.IGNORECASE)
_EPHEMERAL_RE = re.compile(
    r"这次|本轮|当前|现在|临时|稍后|等一下|下一步|接下来|本次任务|这次会话"
)
_DURABLE_RE = re.compile(
    r"记住|以后|长期|永远|偏好|设定|项目|喜欢|习惯|规则|知识|档案"
)
_SYSTEM_MARKERS = re.compile(
    r"enhanced_prompt|harness(?:_template)?|system_prompt|prompt_template|"
    r"产品\s*Harness|系统提示词|增强后\s*Prompt",
    re.IGNORECASE,
)


class InputClassification(BaseModel):
    input_class: str
    reason: str
    signals: list[str] = Field(default_factory=list)


class AdmissionAssessment(BaseModel):
    input_class: str
    decision: str
    worth_remembering: bool
    memory_type: str | None = None
    scope: str = "project"
    confidence: float = 0.5
    pollution_risk: float = 0.0
    source_type: str | None = None
    ttl_seconds: int | None = None
    reason: str = ""


class InputClassifier:
    """Classifies raw input before it can enter the memory pipeline."""

    SYSTEM_SOURCES = {
        "enhanced_prompt",
        "harness_template",
        "system_prompt",
        "prompt_template",
        "provider_prompt",
        "prompt",
    }

    def classify(
        self,
        content: str,
        *,
        source_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> InputClassification:
        metadata = metadata or {}
        text = (content or "").strip()
        source = (source_type or metadata.get("source_type") or "").casefold()
        if (
            source in self.SYSTEM_SOURCES
            or metadata.get("is_enhanced_prompt")
            or metadata.get("is_harness_prompt")
            or _SYSTEM_MARKERS.search(text)
        ):
            return InputClassification(
                input_class=INPUT_SYSTEM,
                reason="system_or_harness_content_must_not_be_user_memory",
                signals=["system_source"],
            )
        if not text:
            return InputClassification(
                input_class=INPUT_INVALID, reason="empty_content"
            )
        if _TEST_RE.match(text):
            return InputClassification(
                input_class=INPUT_TEST, reason="test_or_ping_input"
            )
        if _GREETING_RE.match(text) and len(text) <= 30:
            return InputClassification(
                input_class=INPUT_CHITCHAT, reason="greeting_only"
            )
        if len(text) < 4 or not re.search(r"[\w\u4e00-\u9fff]", text):
            return InputClassification(
                input_class=INPUT_INVALID, reason="too_short_or_symbol_only"
            )
        if _EPHEMERAL_RE.search(text) and not _DURABLE_RE.search(text):
            return InputClassification(
                input_class=INPUT_EPHEMERAL,
                reason="temporary_instruction",
                signals=["ephemeral_marker"],
            )
        return InputClassification(
            input_class=INPUT_CANDIDATE,
            reason="candidate_memory",
        )


class AdmissionPolicy:
    """Combines input class, quality and confidence into accept/quarantine/reject."""

    def __init__(self, classifier: InputClassifier | None = None) -> None:
        self.classifier = classifier or InputClassifier()

    @staticmethod
    def _pollution_risk(
        classification: InputClassification,
        source_type: str | None,
        quality_decision: str | None,
        metadata: dict[str, Any],
    ) -> float:
        if classification.input_class == INPUT_SYSTEM:
            return 1.0
        if classification.input_class in {INPUT_CHITCHAT, INPUT_TEST, INPUT_INVALID}:
            return 0.85
        source = (source_type or "").casefold()
        risk = 0.12
        if source in {"generation_result", "model_summary", "video_summary"}:
            risk = 0.22
        if quality_decision == "fail":
            risk = max(risk, 0.72)
        elif quality_decision == "suspect":
            risk = max(risk, 0.48)
        if metadata.get("pollution_risk") is not None:
            try:
                risk = max(risk, float(metadata["pollution_risk"]))
            except (TypeError, ValueError):
                pass
        return round(min(1.0, risk), 4)

    def assess(
        self,
        content: str,
        *,
        source_type: str | None,
        metadata: dict[str, Any],
        quality_score: float,
        quality_decision: str | None,
        memory_type_hint: str | None = None,
        confidence_quarantine_threshold: float = 0.55,
        pollution_quarantine_threshold: float = 0.65,
    ) -> AdmissionAssessment:
        classification = self.classifier.classify(
            content, source_type=source_type, metadata=metadata
        )
        source = source_type or metadata.get("source_type")
        confidence_raw = metadata.get("confidence", quality_score)
        try:
            confidence = max(0.0, min(1.0, float(confidence_raw)))
        except (TypeError, ValueError):
            confidence = 0.5
        risk = self._pollution_risk(
            classification, source, quality_decision, metadata
        )

        if classification.input_class in {
            INPUT_SYSTEM,
            INPUT_CHITCHAT,
            INPUT_TEST,
            INPUT_INVALID,
        }:
            return AdmissionAssessment(
                input_class=classification.input_class,
                decision=DECISION_REJECT,
                worth_remembering=False,
                memory_type=None,
                scope="session",
                confidence=confidence,
                pollution_risk=risk,
                source_type=source,
                reason=classification.reason,
            )

        if classification.input_class == INPUT_EPHEMERAL:
            return AdmissionAssessment(
                input_class=classification.input_class,
                decision=DECISION_ACCEPT,
                worth_remembering=True,
                memory_type="session_memory",
                scope="session",
                confidence=max(0.35, confidence),
                pollution_risk=risk,
                source_type=source,
                ttl_seconds=7 * 86400,
                reason="ephemeral_instruction_short_ttl",
            )

        if quality_decision == "fail":
            return AdmissionAssessment(
                input_class=classification.input_class,
                decision=DECISION_QUARANTINE,
                worth_remembering=True,
                memory_type="negative_memory",
                scope="project",
                confidence=min(confidence, 0.45),
                pollution_risk=risk,
                source_type=source,
                ttl_seconds=30 * 86400,
                reason="failed_generation_negative_candidate",
            )

        if memory_type_hint == "negative_memory" and not metadata.get(
            "negative_confirmed"
        ):
            return AdmissionAssessment(
                input_class=classification.input_class,
                decision=DECISION_QUARANTINE,
                worth_remembering=True,
                memory_type="negative_memory",
                scope="project",
                confidence=min(confidence, 0.45),
                pollution_risk=risk,
                source_type=source,
                ttl_seconds=30 * 86400,
                reason="single_negative_signal_requires_confirmation",
            )

        if (
            quality_decision == "suspect"
            or confidence < confidence_quarantine_threshold
            or risk >= pollution_quarantine_threshold
        ):
            return AdmissionAssessment(
                input_class=classification.input_class,
                decision=DECISION_QUARANTINE,
                worth_remembering=True,
                memory_type=memory_type_hint,
                scope="project" if memory_type_hint != "user_profile" else "user",
                confidence=confidence,
                pollution_risk=risk,
                source_type=source,
                ttl_seconds=30 * 86400,
                reason="grey_zone_or_low_confidence",
            )

        return AdmissionAssessment(
            input_class=classification.input_class,
            decision=DECISION_ACCEPT,
            worth_remembering=True,
            memory_type=memory_type_hint,
            scope="user" if memory_type_hint == "user_profile" else "project",
            confidence=confidence,
            pollution_risk=risk,
            source_type=source,
            reason="candidate_memory_accepted",
        )
