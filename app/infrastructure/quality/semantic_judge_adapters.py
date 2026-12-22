"""V3-3 optional SemanticJudge adapters (api / evalytic style, lazy + safe fallback).

No optional dependency or network client is imported at module import time.
The composition root passes Mock/SemanticJudge fallbacks; missing credentials,
missing optional modules or runtime failures become explicit degraded state.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

EVALYTIC_MODULES: tuple[str, ...] = (
    "evalytic",
    "evalytic_sdk",
    "strands_agents_evals",
)

SEMANTIC_ASPECTS: dict[str, tuple[str, ...]] = {
    "text": (
        "instruction_following",
        "hallucination_free",
        "topic_relevance",
        "format",
    ),
    "vlm": (
        "text_to_image",
        "text_to_video",
        "character_consistency",
        "style_consistency",
        "first_last_frame_consistency",
    ),
    "cross_modal": ("cross_modal_consistency",),
}


class SemanticJudgeUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class SemanticJudgeRuntime:
    requested_backend: str = "mock"
    backend: str = "mock"
    degraded: bool = False
    degradation_reason: str | None = None
    text_judge: Any | None = None
    vlm_judge: Any | None = None
    cross_modal_judge: Any | None = None
    degraded_judges: dict[str, str] = field(default_factory=dict)


def has_evalytic_dependency() -> str | None:
    for name in EVALYTIC_MODULES:
        try:
            if importlib.util.find_spec(name) is not None:
                return name
        except (ImportError, ValueError):
            continue
    return None


def _verdict_mapping(raw: Any) -> dict[str, Any]:
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    if isinstance(raw, str):
        text = raw.strip()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("semantic_judge_response_not_json") from exc
    if not isinstance(raw, Mapping):
        raise TypeError("semantic_judge_verdict_not_mapping")
    return dict(raw)


def _unwrap_completion(data: Any) -> dict[str, Any]:
    payload = _verdict_mapping(data)
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, Mapping):
            message = first.get("message")
            if isinstance(message, Mapping) and message.get("content") is not None:
                return _verdict_mapping(message.get("content"))
            if first.get("text") is not None:
                return _verdict_mapping(first.get("text"))
    for key in ("verdict", "result", "data"):
        nested = payload.get(key)
        if isinstance(nested, Mapping) and (
            "score" in nested or "overall_score" in nested or "aspects" in nested
        ):
            return dict(nested)
    if "score" not in payload and "overall_score" not in payload:
        aspects = payload.get("aspects")
        if isinstance(aspects, Mapping) and aspects:
            try:
                payload["score"] = sum(
                    float(value) for value in aspects.values()
                ) / len(aspects)
            except (TypeError, ValueError):
                pass
        else:
            raise ValueError("semantic_judge_verdict_missing_score")
    return payload


class ApiSemanticJudge:
    """Lazy HTTP SemanticJudge adapter (OpenAI-compatible or direct verdict)."""

    backend = "api"

    def __init__(
        self,
        kind: str,
        *,
        base_url: str | None,
        api_key: str | None,
        model: str | None = None,
        client: Any | None = None,
        timeout_ms: int = 3000,
    ) -> None:
        self.kind = kind if kind in SEMANTIC_ASPECTS else "text"
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip() or None
        self.model = model or "semantic-judge"
        self.client = client
        self.timeout_ms = max(100, int(timeout_ms or 3000))
        self.name = f"api_{self.kind}_judge"
        self.supports_media = self.kind in {"vlm", "cross_modal"}

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key) or self.client is not None

    def _url(self) -> str:
        base = self.base_url or "http://semantic-judge.local"
        if base.endswith(("/chat/completions", "/judge", "/evaluate")):
            return base
        return base + "/chat/completions"

    def _post(self, payload: dict[str, Any]) -> Any:
        url = self._url()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        from app.core.observability.tracing import outgoing_trace_headers

        headers.update(outgoing_trace_headers())
        timeout = self.timeout_ms / 1000.0
        if self.client is not None:
            post = getattr(self.client, "post", None)
            if callable(post):
                return post(url, json=payload, headers=headers, timeout=timeout)
            request = getattr(self.client, "request", None)
            if callable(request):
                return request(
                    "POST", url, json=payload, headers=headers, timeout=timeout
                )
            raise TypeError("semantic_judge_client_missing_post")
        import httpx  # lazy optional external call

        with httpx.Client(timeout=timeout) as http:
            return http.post(url, json=payload, headers=headers)

    def judge(
        self,
        prompt: str,
        content: str,
        *,
        media: list[str] | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise SemanticJudgeUnavailable("missing_credentials:semantic_judge")
        user_text = (
            f"Kind: {self.kind}\n"
            f"PROMPT:\n{prompt[:6000]}\nCONTENT:\n{content[:12000]}"
        )
        if self.supports_media and media:
            user_content: Any = [{"type": "text", "text": user_text}]
            user_content.extend(
                {"type": "image_url", "image_url": {"url": item}}
                for item in media
            )
        else:
            user_content = user_text
        payload = {
            "model": self.model,
            "kind": self.kind,
            "aspects": list(SEMANTIC_ASPECTS[self.kind]),
            "messages": [
                {
                    "role": "system",
                    "content": "Return only JSON with score/aspects/failure_modes/details.",
                },
                {
                    "role": "user",
                    "content": user_content,
                },
            ],
            "prompt": prompt[:6000],
            "content": content[:12000],
            "media_count": len(media or []) if self.supports_media else 0,
        }
        response = self._post(payload)
        status_code = int(getattr(response, "status_code", 200) or 0)
        if status_code >= 400:
            raise RuntimeError(f"semantic_judge_http_status:{status_code}")
        data = response.json() if hasattr(response, "json") else response
        verdict = _unwrap_completion(data)
        verdict.setdefault("judge", self.name)
        details = dict(verdict.get("details") or {})
        details.setdefault("backend", "api")
        details.setdefault("model", self.model)
        verdict["details"] = details
        return verdict


class EvalyticSemanticJudge:
    """Lazy evalytic/strands-agents-evals style judge adapter."""

    backend = "evalytic"

    def __init__(
        self,
        kind: str,
        *,
        model: str | None = None,
        module_name: str | None = None,
    ) -> None:
        self.kind = kind if kind in SEMANTIC_ASPECTS else "text"
        self.model = model or "evalytic-semantic-judge"
        self.module_name = module_name
        self.name = f"evalytic_{self.kind}_judge"

    def judge(self, prompt: str, content: str) -> dict[str, Any]:
        module_name = self.module_name or has_evalytic_dependency()
        if not module_name:
            raise SemanticJudgeUnavailable("missing_dependency:evalytic")
        module = importlib.import_module(module_name)
        function = None
        for name in ("judge", "evaluate", "score"):
            candidate = getattr(module, name, None)
            if callable(candidate):
                function = candidate
                break
        if function is None:
            raise SemanticJudgeUnavailable("evalytic_interface_missing")
        try:
            raw = function(
                prompt=prompt,
                content=content,
                kind=self.kind,
                aspects=list(SEMANTIC_ASPECTS[self.kind]),
            )
        except TypeError:
            raw = function(prompt, content)
        verdict = _unwrap_completion(raw)
        verdict.setdefault("judge", self.name)
        details = dict(verdict.get("details") or {})
        details.setdefault("backend", "evalytic")
        details.setdefault("model", self.model)
        verdict["details"] = details
        return verdict


def build_semantic_judge_runtime(
    settings: Any,
    *,
    fallback_text: Any,
    fallback_vlm: Any,
    fallback_cross: Any,
    client: Any | None = None,
    on_degrade: Callable[[str], None] | None = None,
) -> SemanticJudgeRuntime:
    requested = (
        str(getattr(settings, "semantic_judge_backend", "mock") or "mock")
        .strip()
        .casefold()
        or "mock"
    )

    def _fallback(
        degraded: bool, reason: str | None, backend: str
    ) -> SemanticJudgeRuntime:
        degraded_judges: dict[str, str] = {}
        if degraded and reason:
            for kind in ("text", "vlm", "cross_modal"):
                degraded_judges[kind] = reason
            if on_degrade is not None:
                try:
                    on_degrade(reason)
                except Exception:
                    pass
        return SemanticJudgeRuntime(
            requested_backend=requested,
            backend=backend,
            degraded=degraded,
            degradation_reason=reason,
            text_judge=fallback_text,
            vlm_judge=fallback_vlm,
            cross_modal_judge=fallback_cross,
            degraded_judges=degraded_judges,
        )

    if requested == "mock":
        return _fallback(False, None, "mock")
    if requested == "api":
        base_url = getattr(settings, "semantic_judge_base_url", None)
        api_key = getattr(settings, "semantic_judge_api_key", None)
        if client is None and (not base_url or not api_key):
            return _fallback(True, "missing_credentials:semantic_judge", "mock")
        model = getattr(settings, "semantic_judge_model", None) or "semantic-judge"
        return SemanticJudgeRuntime(
            requested_backend=requested,
            backend="api",
            degraded=False,
            degradation_reason=None,
            text_judge=ApiSemanticJudge(
                "text",
                base_url=base_url,
                api_key=api_key,
                model=model,
                client=client,
            ),
            vlm_judge=ApiSemanticJudge(
                "vlm",
                base_url=base_url,
                api_key=api_key,
                model=model,
                client=client,
            ),
            cross_modal_judge=ApiSemanticJudge(
                "cross_modal",
                base_url=base_url,
                api_key=api_key,
                model=model,
                client=client,
            ),
        )
    if requested == "evalytic":
        module_name = has_evalytic_dependency()
        if module_name is None:
            return _fallback(True, "missing_dependency:evalytic", "mock")
        model = getattr(settings, "semantic_judge_model", None) or "evalytic"
        return SemanticJudgeRuntime(
            requested_backend=requested,
            backend="evalytic",
            degraded=False,
            degradation_reason=None,
            text_judge=EvalyticSemanticJudge(
                "text", model=model, module_name=module_name
            ),
            vlm_judge=EvalyticSemanticJudge(
                "vlm", model=model, module_name=module_name
            ),
            cross_modal_judge=EvalyticSemanticJudge(
                "cross_modal", model=model, module_name=module_name
            ),
        )
    return _fallback(
        True, f"unsupported_semantic_judge_backend:{requested}", "mock"
    )


__all__ = [
    "ApiSemanticJudge",
    "EVALYTIC_MODULES",
    "EvalyticSemanticJudge",
    "SEMANTIC_ASPECTS",
    "SemanticJudgeRuntime",
    "SemanticJudgeUnavailable",
    "build_semantic_judge_runtime",
    "has_evalytic_dependency",
]
