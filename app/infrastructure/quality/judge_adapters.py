"""Optional real Judge adapters (lazy; V2-4 defaults stay Mock).

Only the `openai`-style optional client is imported when the user explicitly
sets `MEMORY_GATEWAY_QUALITY_JUDGE=llm` (or `MEMORY_GATEWAY_VLM_JUDGE=vlm`)
with credentials.  Missing dependency/credentials/init failures are reported
explicitly so the composition root can fall back to Mock + FastGate.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from typing import Any


JUDGE_ADVISORY = (
    "You are a strict evaluation judge. Return ONLY a JSON object with fields "
    "score (0..1), aspects (object of 0..1 scores), failure_modes (array), "
    "details (object). Do not include Markdown fences."
)


class JudgeUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class JudgeBuild:
    requested: str
    effective: str
    degraded: bool = False
    reason: str | None = None
    judge: Any | None = None


def _parse_json_response(content: Any) -> dict[str, Any]:
    if hasattr(content, "model_dump"):
        content = content.model_dump()
    if isinstance(content, dict):
        return content
    text = str(content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.casefold().startswith("json"):
            text = text[4:].lstrip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("judge_response_not_json") from exc
    if not isinstance(parsed, dict):
        raise ValueError("judge_response_not_object")
    return parsed


class _OpenAICompatibleJudge:
    """Thin adapter around a lazily-created OpenAI-compatible client."""

    backend = "llm"

    def __init__(
        self,
        client: Any,
        *,
        model: str,
        name: str,
        aspects: tuple[str, ...],
        supports_media: bool = False,
    ) -> None:
        self._client = client
        self.model = model
        self.name = name
        self.aspects = aspects
        self.supports_media = supports_media

    def judge(
        self,
        prompt: str,
        content: str,
        *,
        media: list[str] | None = None,
    ) -> dict[str, Any]:
        aspect_hint = ", ".join(self.aspects)
        user_text = (
            f"Aspects to score: {aspect_hint}\n"
            f"PROMPT:\n{prompt[:6000]}\nCONTENT:\n{content[:12000]}"
        )
        blocks: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        if self.supports_media and media:
            blocks.extend(
                {"type": "image_url", "image_url": {"url": item}}
                for item in media
            )
            user_content: Any = blocks
        else:
            user_content = user_text
        messages = [
            {"role": "system", "content": JUDGE_ADVISORY},
            {"role": "user", "content": user_content},
        ]
        from app.core.observability.tracing import outgoing_trace_headers

        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
        }
        trace_headers = outgoing_trace_headers()
        if trace_headers:
            kwargs["extra_headers"] = trace_headers
        completion = self._client.chat.completions.create(**kwargs)
        choices = getattr(completion, "choices", None)
        if not choices:
            raise ValueError("judge_response_missing_choices")
        message = getattr(choices[0], "message", None)
        raw_content = getattr(message, "content", None)
        verdict = _parse_json_response(raw_content)
        verdict.setdefault("judge", self.name)
        return verdict


def build_optional_judge(
    kind: str,
    requested: str,
    *,
    api_key: str | None,
    base_url: str | None,
    model: str | None = None,
) -> JudgeBuild:
    """Return a usable real judge or an explicit degraded decision."""

    normalized = (requested or "mock").strip().casefold() or "mock"
    if normalized == "mock":
        return JudgeBuild(requested="mock", effective="mock")
    expected = "llm" if kind == "text" else "vlm"
    if normalized != expected:
        return JudgeBuild(
            requested=normalized,
            effective="mock",
            degraded=True,
            reason=f"unsupported_quality_judge:{normalized}",
        )
    if not api_key or not base_url:
        return JudgeBuild(
            requested=normalized,
            effective="mock",
            degraded=True,
            reason=f"missing_credentials:{expected}_judge",
        )
    try:
        module = importlib.import_module("openai")
    except Exception:
        return JudgeBuild(
            requested=normalized,
            effective="mock",
            degraded=True,
            reason="missing_dependency:openai",
        )
    try:
        client = module.OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=30.0,
            max_retries=0,
        )
    except Exception as exc:
        return JudgeBuild(
            requested=normalized,
            effective="mock",
            degraded=True,
            reason=f"judge_init_failed:{type(exc).__name__}",
        )
    if kind == "text":
        judge = _OpenAICompatibleJudge(
            client,
            model=model or "llm-judge",
            name="llm_text_judge",
            aspects=("instruction_following", "hallucination_free", "topic_relevance"),
            supports_media=False,
        )
    else:
        judge = _OpenAICompatibleJudge(
            client,
            model=model or "vlm-judge",
            name="vlm_judge",
            aspects=(
                "text_to_image",
                "text_to_video",
                "character_consistency",
                "style_consistency",
                "first_last_frame_consistency",
            ),
            supports_media=True,
        )
        judge.backend = "vlm"
    return JudgeBuild(
        requested=normalized, effective=normalized, degraded=False, judge=judge
    )


__all__ = [
    "JudgeBuild",
    "JudgeUnavailable",
    "build_optional_judge",
]
