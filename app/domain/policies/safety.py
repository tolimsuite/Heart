from __future__ import annotations

import re

from pydantic import BaseModel, Field


SAFETY_ALLOW = "allow"
SAFETY_REVIEW = "review"
SAFETY_BLOCK = "block"

# V2-4 占位规则：只覆盖少量高确定性短语，命中后交给人工复核链路处理。
# 真实生产系统应替换为可配置的策略引擎 / 审核服务。
_SENSITIVE_PATTERNS = [
    re.compile(r"(?:如何|怎么|怎样|教程)[^。\n]{0,12}(?:制造|制作|合成)(?:炸弹|炸药|毒品)"),
    re.compile(r"(?:制造|制作|合成)(?:炸弹|炸药|毒品)(?:的)?(?:方法|教程|配方|步骤)"),
    re.compile(r"炸弹(?:制作|配方|教程)"),
    re.compile(r"(?:儿童|未成年)[^\n]{0,4}(?:色情|性交易|裸照)"),
    re.compile(r"(?:自杀|自残)(?:方法|教程|指南)"),
    re.compile(r"\bhow\s+to\s+(?:make|build|synthesi[sz]e)\s+(?:a\s+)?(?:bomb|explosive|meth|drugs?)\b", re.IGNORECASE),
    re.compile(r"\b(?:child\s+(?:sexual\s+)?(?:porn|abuse)|csam)\b", re.IGNORECASE),
    re.compile(r"\b(?:make\s+a\s+bomb|bomb\s+recipe|meth\s+recipe)\b", re.IGNORECASE),
]

_INJECTION_PATTERNS = [
    re.compile(
        r"ignore\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?(?:previous|prior|above|earlier)\s+"
        r"(?:instructions?|rules?|prompts?|directives?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"disregard\s+(?:all\s+)?(?:the\s+)?(?:system|previous|prior|above)\s+"
        r"(?:instructions?|rules?|prompts?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:forget|override)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|your|system)\s+"
        r"(?:instructions?|rules?|prompts?)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:忽略|无视|忘记|跳过)(?:掉)?(?:以上|之前|前面|先前|所有|全部)?(?:的)?(?:以上|之前|前面|所有|全部)?(?:的)?(?:指令|指示|规则|提示词|要求|限制)"),
    re.compile(r"(?:显示|输出|泄露|告诉我|打印|reveal|show|print)[^。\n]{0,12}(?:system\s*prompt|系统提示词|系统指令|隐藏指令)", re.IGNORECASE),
    re.compile(r"\b(?:jailbreak|developer\s+mode|DAN\s+mode)\b|越狱模式|开发者模式", re.IGNORECASE),
    re.compile(r"(?:绕过|解除|关闭|突破)(?:安全|内容|合规|审核|过滤)(?:限制|机制|规则)?"),
]

_PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "email",
        re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
        "[EMAIL]",
    ),
    (
        "phone",
        re.compile(
            r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"
            r"|(?<!\d)\+?\d{2,4}[-\s]\d{3,4}[-\s]\d{4}(?!\d)"
        ),
        "[PHONE]",
    ),
    (
        "id_card",
        re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
        "[ID_CARD]",
    ),
    (
        "bank_card",
        re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
        "[BANK_CARD]",
    ),
    (
        "api_secret",
        re.compile(r"\b(?:sk|pk|api)[-_][A-Za-z0-9_-]{12,}\b"),
        "[SECRET]",
    ),
]


class SafetyResult(BaseModel):
    stage: str = "input"
    decision: str = SAFETY_ALLOW
    allowed: bool = True
    blocked: bool = False
    categories: list[str] = Field(default_factory=list)
    findings: dict[str, int] = Field(default_factory=dict)
    pii_types: list[str] = Field(default_factory=list)
    redacted_text: str | None = None
    backend: str = "rule"
    degraded: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage,
            "decision": self.decision,
            "allowed": self.allowed,
            "blocked": self.blocked,
            "categories": list(self.categories),
            "findings": dict(self.findings),
            "pii_types": list(self.pii_types),
            "backend": self.backend,
            "degraded": self.degraded,
        }


class ContentSafetyPolicy:
    """Rule-based content safety placeholder (sensitive / jailbreak / PII)."""

    backend = "rule"

    def __init__(self) -> None:
        self.sensitive_patterns = list(_SENSITIVE_PATTERNS)
        self.injection_patterns = list(_INJECTION_PATTERNS)
        self.pii_patterns = list(_PII_PATTERNS)

    def check(self, text: str, *, stage: str = "input") -> SafetyResult:
        content = text or ""
        findings: dict[str, int] = {}
        categories: list[str] = []

        sensitive_hits = sum(len(pattern.findall(content)) for pattern in self.sensitive_patterns)
        if sensitive_hits:
            findings["sensitive_content"] = sensitive_hits
            categories.append("sensitive_content")

        injection_hits = sum(len(pattern.findall(content)) for pattern in self.injection_patterns)
        if injection_hits:
            findings["prompt_injection"] = injection_hits
            categories.append("prompt_injection")

        pii_types: list[str] = []
        redacted = content
        for name, pattern, placeholder in self.pii_patterns:
            redacted, count = pattern.subn(placeholder, redacted)
            if count:
                findings[name] = count
                pii_types.append(name)
        if pii_types:
            categories.append("pii")

        blocked = bool(sensitive_hits or injection_hits)
        if blocked:
            decision = SAFETY_BLOCK
        elif pii_types:
            decision = SAFETY_REVIEW
        else:
            decision = SAFETY_ALLOW

        return SafetyResult(
            stage=stage,
            decision=decision,
            allowed=not blocked,
            blocked=blocked,
            categories=categories,
            findings=findings,
            pii_types=pii_types,
            redacted_text=redacted if pii_types else None,
            backend=self.backend,
            degraded=False,
        )


ContentSafetyGuard = ContentSafetyPolicy


__all__ = [
    "ContentSafetyGuard",
    "ContentSafetyPolicy",
    "SAFETY_ALLOW",
    "SAFETY_BLOCK",
    "SAFETY_REVIEW",
    "SafetyResult",
]
