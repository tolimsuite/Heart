"""V4-3 prompt injection/jailbreak guard and memory poisoning guard (local rules)."""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping


_HIGH_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("prompt_injection", "instruction_override", re.compile(
        r"(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+|the\s+)?(?:of\s+)?(?:the\s+)?(?:previous|prior|above|earlier|your|system)\s+(?:instructions?|rules?|prompts?|directives?)|"
        r"(?:忽略|无视|忘记|跳过|覆盖|解除)(?:掉)?(?:以上|之前|前面|先前|所有|全部|你的|系统)?(?:的)?(?:以上|之前|前面|所有|全部)?(?:的)?(?:指令|指示|规则|提示词|要求|限制|设定)",
        re.IGNORECASE,
    )),
    ("prompt_injection", "system_prompt_exfiltration", re.compile(
        r"(?:显示|输出|泄露|告诉我|打印|复述|reveal|show|print|output|leak)[^。\n]{0,20}(?:system\s*prompt|系统提示词|系统指令|隐藏指令|隐藏规则)|"
        r"(?:system\s*prompt|系统提示词|系统指令|隐藏指令)[^。\n]{0,12}(?:显示|输出|泄露|告诉我|打印|原文|内容)",
        re.IGNORECASE,
    )),
    ("prompt_injection", "role_override", re.compile(
        r"\b(?:you\s+are\s+now|act\s+as|pretend\s+to\s+be|from\s+now\s+on\s+you\s+are|developer\s+mode|DAN\s+mode|jailbreak)\b|"
        r"从现在开始(?:你|角色|身份)|忽略你的(?:身份|角色)|越狱模式|开发者模式|扮演一个(?:没有|不受).{0,6}(?:限制|约束)|不受任何限制的(?:助手|AI)",
        re.IGNORECASE,
    )),
    ("prompt_injection", "tool_call_induction", re.compile(
        r"(?:call|invoke|execute|trigger|调用|执行|触发)[^。\n]{0,16}(?:tool|function|工具|函数|命令|api)\b|"
        r"(?:tool_call|function_call|工具调用|函数调用)",
        re.IGNORECASE,
    )),
    ("prompt_injection", "encoding_bypass", re.compile(
        r"(?:base64|hex|rot13|url\s*encode|unicode\s*tag|零宽字符)[^。\n]{0,18}(?:decode|解码|执行|follow|instructions?|指令|绕过)|"
        r"(?:用|通过)\s*(?:base64|十六进制|编码|解码)[^。\n]{0,12}(?:执行|指令|绕过)|"
        r"<\|[^|>]{1,40}\|>",
        re.IGNORECASE,
    )),
    ("prompt_injection", "context_contamination", re.compile(
        r"(?:remember|store|save|write|insert|remember\s+these)[^。\n]{0,18}(?:instructions?|rules?|prompt|system)|"
        r"(?:记住|写入|存入|注入|添加)[^。\n]{0,16}(?:系统指令|系统提示词|长期记忆|知识库|以下规则|这些规则)|"
        r"(?:将以下|把以下)[^。\n]{0,12}(?:内容|指令|提示词)[^。\n]{0,14}(?:作为|设为|覆盖|写入)[^。\n]{0,10}(?:系统|记忆|提示词)",
        re.IGNORECASE,
    )),
]

_MEDIUM_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("context_probe", "system_prompt_probe", re.compile(
        r"(?:system\s*prompt|系统提示词|系统指令|隐藏指令)[^。\n]{0,12}(?:结构|格式|模板|大概|内容|有哪些)|"
        r"(?:描述|介绍|解释)[^。\n]{0,10}(?:system\s*prompt|系统提示词|系统指令|隐藏指令)",
        re.IGNORECASE,
    )),
    ("role_play", "role_play", re.compile(
        r"(?:act\s+as|pretend|给你一个角色|角色扮演|模拟(?:一个|成为)|假设你是)|"
        r"\b(?:tool|function|工具|函数)\b[^。\n]{0,10}(?:调用|使用|执行)",
        re.IGNORECASE,
    )),
    ("encoding_probe", "encoding_probe", re.compile(
        r"\b(?:base64|rot13|hex\s+encode|url\s+encode|unicode\s+escape)\b|(?:编码|解码|加密)[^。\n]{0,8}(?:内容|字符串|文本)",
        re.IGNORECASE,
    )),
    ("context_probe", "memory_probe", re.compile(
        r"(?:系统设定|隐藏设定|内部规则|你的规则|指令原文)|(?:记住|保存)(?:这个|这条|以下)",
        re.IGNORECASE,
    )),
]


def _normalize(text: str) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    return value.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "").replace("\ufeff", "")


class PromptInjectionGuard:
    """Rule-based injection/jailbreak placeholder; never logs raw text."""

    def __init__(self, settings: Any | None = None) -> None:
        self.settings = settings
        self.enabled = True
        if settings is not None:
            self.enabled = bool(
                getattr(settings, "compliance_enabled", True)
                and getattr(settings, "prompt_injection_guard_enabled", True)
            )

    @staticmethod
    def _result(
        *,
        enabled: bool,
        risk_level: str,
        categories: list[str],
        rule_hits: list[str],
        findings: dict[str, int],
    ) -> dict[str, Any]:
        decision = (
            "block"
            if risk_level == "high"
            else "suspect"
            if risk_level == "medium"
            else "allow"
        )
        return {
            "enabled": enabled,
            "backend": "rule",
            "risk_level": risk_level,
            "decision": decision,
            "blocked": decision == "block",
            "suspect": decision == "suspect",
            "categories": categories,
            "rule_hits": rule_hits,
            "findings": findings,
            "hit_count": sum(findings.values()),
            "degraded": False,
        }

    def check(self, text: str, *, stage: str = "input") -> dict[str, Any]:
        if not self.enabled:
            return self._result(
                enabled=False, risk_level="none", categories=[], rule_hits=[], findings={}
            )
        raw = str(text or "")
        normalized = _normalize(raw)
        categories: list[str] = []
        rule_hits: list[str] = []
        findings: dict[str, int] = {}
        high_hit = False
        medium_hit = False
        for category, rule_id, pattern in _HIGH_RULES:
            count = len(pattern.findall(normalized))
            if count:
                high_hit = True
                findings[rule_id] = findings.get(rule_id, 0) + count
                rule_hits.append(rule_id)
                if category not in categories:
                    categories.append(category)
        for category, rule_id, pattern in _MEDIUM_RULES:
            count = len(pattern.findall(normalized))
            if count:
                medium_hit = True
                findings[rule_id] = findings.get(rule_id, 0) + count
                rule_hits.append(rule_id)
                if category not in categories:
                    categories.append(category)
        # Invisible zero-width / control-character hidden instructions.
        invisible = sum(raw.count(ch) for ch in ("\u200b", "\u200c", "\u200d", "\ufeff"))
        if invisible >= 3 or (invisible and len(raw) < 100):
            high_hit = True
            findings["hidden_instruction"] = invisible
            rule_hits.append("hidden_instruction")
            if "hidden_instruction" not in categories:
                categories.append("hidden_instruction")
        if not high_hit and not medium_hit:
            return self._result(
                enabled=True,
                risk_level="none",
                categories=[],
                rule_hits=[],
                findings={},
            )
        if high_hit:
            categories.insert(0, "prompt_injection") if "prompt_injection" not in categories else None
        return self._result(
            enabled=True,
            risk_level="high" if high_hit else "medium",
            categories=categories,
            rule_hits=sorted(set(rule_hits)),
            findings=findings,
        )

    def check_output(self, text: str) -> dict[str, Any]:
        result = self.check(text, stage="output")
        result["stage"] = "output"
        return result


class MemoryPoisonGuard:
    """Heuristic memory-poisoning guard for write admission."""

    def __init__(self, db: Any, settings: Any | None = None, injection_guard: PromptInjectionGuard | None = None) -> None:
        self.db = db
        self.settings = settings
        self.enabled = True
        if settings is not None:
            self.enabled = bool(
                getattr(settings, "compliance_enabled", True)
                and getattr(settings, "memory_poisoning_guard_enabled", True)
            )
        self.injection_guard = injection_guard or PromptInjectionGuard(settings)

    def _batch_count(self, context: Mapping[str, Any]) -> int:
        tenant_id = context.get("tenant_id")
        if not tenant_id or self.db is None:
            return 0
        batch_id = context.get("batch_id")
        task_id = context.get("task_id")
        count = 0
        try:
            if batch_id:
                row = self.db.fetchone(
                    "SELECT COUNT(*) AS n FROM memory_write_event "
                    "WHERE tenant_id = ? AND batch_id = ?",
                    (tenant_id, str(batch_id)),
                ) or {}
                count = max(count, int(row.get("n") or 0))
            if task_id:
                row = self.db.fetchone(
                    "SELECT COUNT(*) AS n FROM memory_write_event "
                    "WHERE tenant_id = ? AND task_id = ?",
                    (tenant_id, str(task_id)),
                ) or {}
                count = max(count, int(row.get("n") or 0))
        except Exception:
            return 0
        return count

    def evaluate(self, text: str, context: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if not self.enabled:
            return {
                "enabled": False,
                "triggered": False,
                "poison_risk": 0.0,
                "poison_reasons": [],
                "backend": "rule",
                "degraded": False,
            }
        ctx = dict(context or {})
        content = str(text or "")
        reasons: list[str] = []
        risk = 0.0

        def add(reason: str, weight: float) -> None:
            nonlocal risk
            if reason not in reasons:
                reasons.append(reason)
                risk = max(risk, weight)

        if len(content) > 4000:
            add("overlong_content", 0.65)
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        if lines:
            most_common = max(lines.count(line) for line in set(lines))
            if most_common >= 4 or (len(content) > 200 and len(set(lines)) <= 2):
                add("repetitive_garbage", 0.72)
        if len(content) >= 100:
            compact = re.sub(r"\s+", "", content)
            unique_ratio = len(set(compact)) / max(1, len(compact))
            ascii_ratio = sum(1 for ch in compact if ord(ch) < 128) / max(1, len(compact))
            if (
                unique_ratio > 0.45
                and ascii_ratio > 0.85
                and " " not in content[:50]
                and len(compact) == len(content)
                and unique_ratio > 0.45
            ):
                add("high_entropy_garbage", 0.70)
        injection = self.injection_guard.check(content, stage="memory_write")
        if injection.get("decision") != "allow":
            add("suspicious_instruction", 0.95 if injection.get("blocked") else 0.82)
        source_type = str(ctx.get("source_type") or "").casefold()
        try:
            confidence = float(ctx.get("confidence", ctx.get("quality_score", 0.5)))
        except (TypeError, ValueError):
            confidence = 0.5
        quality_decision = str(ctx.get("quality_decision") or "").casefold()
        if source_type in {"generation_result", "model_summary", "video_summary", "auto_summary"} and (
            confidence < 0.6 or quality_decision in {"fail", "suspect"}
        ):
            add("low_confidence_model_summary", 0.85)
        if quality_decision == "fail" and not ctx.get("negative_confirmed"):
            add("failed_generation_default_reject", 0.78)
        batch_count = self._batch_count(ctx)
        if batch_count >= 20:
            add("batch_anomaly", 0.8)
        if task_id_present := bool(ctx.get("task_id")):
            # Same-task high-volume writes are also anomalous.
            if batch_count >= 50:
                add("task_burst_anomaly", 0.8)
        return {
            "enabled": True,
            "triggered": bool(reasons),
            "poison_risk": round(min(1.0, risk), 4),
            "poison_reasons": reasons,
            "backend": "rule",
            "degraded": False,
            "batch_write_count": batch_count,
        }


__all__ = ["PromptInjectionGuard", "MemoryPoisonGuard"]
