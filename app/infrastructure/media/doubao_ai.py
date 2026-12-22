"""Optional real Doubao/OpenAI-compatible AI node adapters (V7/X).

These call chat/completions or embeddings only when the caller explicitly
selects a real backend and configures a key/model. Any missing config, HTTP
error, or invalid response raises and is converted to the existing explicit
degraded fallback by _FallbackAdapter.run(). No key is logged or persisted.
"""

from __future__ import annotations

import base64
import json
import mimetypes
from pathlib import Path
from typing import Any

from app.domain.ids import new_id, sha256_text
from app.infrastructure.media.adapters import _DependencyUnavailable, _FallbackAdapter


DEFAULT_DOUBAO_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"


def _text_from_completion(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        raise _DependencyUnavailable("doubao_response_missing_choices")
    message = choices[0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not content:
        raise _DependencyUnavailable("doubao_response_missing_content")
    return str(content).strip()


def _json_from_text(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].strip().lower().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError) as exc:
        raise _DependencyUnavailable("doubao_response_not_json") from exc
    if not isinstance(parsed, dict):
        raise _DependencyUnavailable("doubao_response_not_object")
    return parsed


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in out:
            out.append(text[:120])
    return out[:20]


class _DoubaoAIAdapter(_FallbackAdapter):
    def __init__(self, fallback: Any, settings: Any = None, *, client: Any | None = None) -> None:
        super().__init__(fallback, settings)
        self._client = client

    def _require_doubao(self, credential_label: str) -> tuple[str, str]:
        settings = self.settings
        api_key = getattr(settings, "doubao_api_key", None) if settings is not None else None
        if not api_key:
            raise _DependencyUnavailable(f"missing_credentials:{credential_label}")
        base_url = (
            getattr(settings, "doubao_base_url", None) if settings is not None else None
        ) or DEFAULT_DOUBAO_BASE_URL
        return str(api_key), str(base_url).rstrip("/")

    def _model(self, attribute: str, label: str) -> str:
        model = getattr(self.settings, attribute, None) if self.settings is not None else None
        if not model:
            raise _DependencyUnavailable(f"missing_model:{label}")
        return str(model)

    def _post_json(self, path: str, payload: dict[str, Any], credential_label: str) -> dict[str, Any]:
        import httpx

        api_key, base_url = self._require_doubao(credential_label)
        timeout_ms = int(getattr(self.settings, "provider_timeout_ms", 30000) or 30000)
        client = self._client or httpx.Client(timeout=timeout_ms / 1000.0)
        try:
            response = client.post(
                f"{base_url}{path}",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
                timeout=timeout_ms / 1000.0,
            )
        except httpx.TimeoutException as exc:
            raise _DependencyUnavailable("doubao_timeout") from exc
        except httpx.HTTPError as exc:
            raise _DependencyUnavailable(f"doubao_http_error:{type(exc).__name__}") from exc
        finally:
            if self._client is None:
                client.close()
        if response.status_code >= 400:
            raise _DependencyUnavailable(f"doubao_http_status:{response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise _DependencyUnavailable("doubao_response_invalid_json") from exc
        if not isinstance(data, dict):
            raise _DependencyUnavailable("doubao_response_not_object")
        return data


class DoubaoVisionCaptionAI(_DoubaoAIAdapter):
    requested_backend = "doubao_vision"
    dependency_modules = ("httpx",)

    def _image_url(self, image_uri: Any) -> str:
        uri = str(image_uri or "").strip()
        if not uri:
            raise _DependencyUnavailable("missing_asset:visual_caption")
        if uri.startswith(("http://", "https://")):
            return uri
        if uri.startswith("local://") and self.settings is not None:
            root = Path(self.settings.object_dir).resolve()
            candidate = (root / uri[len("local://"):]).resolve()
            if root not in candidate.parents and candidate != root:
                raise _DependencyUnavailable("invalid_asset_uri:visual_caption")
            path = candidate
        else:
            path = Path(uri)
        if not path.is_file():
            raise _DependencyUnavailable("missing_asset:visual_caption")
        if path.stat().st_size > 20 * 1024 * 1024:
            raise _DependencyUnavailable("asset_too_large:visual_caption")
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def _run_real(self, payload: Any) -> Any:
        self._require_doubao("doubao_vision")
        model = self._model("doubao_vision_model", "doubao_vision")
        image_url = self._image_url(getattr(payload, "image_uri", None))
        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "请严格依据图片，用一句中文描述主体、场景、光线和画质；"
                            "只返回 JSON：{\"caption\":\"...\",\"confidence\":0.0-1.0}。"
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }
        ]
        data = self._post_json(
            "/chat/completions",
            {"model": model, "messages": messages, "stream": False},
            "doubao_vision",
        )
        raw = _text_from_completion(data)
        parsed: dict[str, Any] = {}
        try:
            parsed = _json_from_text(raw)
        except _DependencyUnavailable:
            parsed = {}
        caption = str(parsed.get("caption") or raw).strip()
        if not caption:
            raise _DependencyUnavailable("doubao_vision_empty_caption")
        try:
            confidence = float(parsed.get("confidence", 0.8))
        except (TypeError, ValueError):
            confidence = 0.8
        if not 0.0 <= confidence <= 1.0:
            confidence = 0.8
        return self.output_schema(caption=caption[:4000], confidence=confidence)


class DoubaoSummaryAI(_DoubaoAIAdapter):
    requested_backend = "llm"
    dependency_modules = ("httpx",)

    def _run_real(self, payload: Any) -> Any:
        model = self._model("doubao_summary_model", "doubao_summary")
        context = {
            "description": str(getattr(payload, "description", "") or ""),
            "caption": str(getattr(payload, "caption", "") or ""),
            "asr_text": str(getattr(payload, "asr_text", "") or ""),
            "ocr_text": str(getattr(payload, "ocr_text", "") or ""),
        }
        system_prompt = (
            "你是视频分镜摘要器。结合镜头描述、视觉 caption、语音和 OCR，"
            "返回严格 JSON：{\"summary\":字符串,\"entities\":字符串数组,\"keywords\":字符串数组,\"quality_score\":0到1的数,\"title\":字符串}。"
            "不要虚构输入中没有的事实，不要 Markdown fence。"
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]
        data = self._post_json(
            "/chat/completions",
            {"model": model, "messages": messages, "temperature": 0.2, "stream": False},
            "doubao_summary",
        )
        parsed = _json_from_text(_text_from_completion(data))
        summary = str(parsed.get("summary") or "").strip()
        if not summary:
            raise _DependencyUnavailable("doubao_summary_empty")
        try:
            quality = max(0.0, min(1.0, float(parsed.get("quality_score", 0.8))))
        except (TypeError, ValueError):
            quality = 0.8
        return self.output_schema(
            summary=summary[:12000],
            entities=_string_list(parsed.get("entities")),
            keywords=_string_list(parsed.get("keywords")),
            quality_score=round(quality, 4),
            title=str(parsed.get("title") or "")[:200],
        )


class DoubaoEmbeddingAI(_DoubaoAIAdapter):
    requested_backend = "doubao"
    dependency_modules = ("httpx",)

    def _run_real(self, payload: Any) -> Any:
        model = self._model("doubao_embedding_model", "doubao_embedding")
        text = str(getattr(payload, "text", "") or "")
        if not text.strip():
            raise _DependencyUnavailable("empty_embedding_text")
        data = self._post_json(
            "/embeddings",
            {"model": model, "input": text},
            "doubao_embedding",
        )
        rows = data.get("data") or []
        if not rows or not isinstance(rows[0], dict):
            raise _DependencyUnavailable("doubao_embedding_missing_data")
        raw_vector = rows[0].get("embedding")
        if not isinstance(raw_vector, list) or not raw_vector:
            raise _DependencyUnavailable("doubao_embedding_empty_vector")
        try:
            vector = [float(value) for value in raw_vector]
        except (TypeError, ValueError) as exc:
            raise _DependencyUnavailable("doubao_embedding_invalid_vector") from exc
        expected_dimensions = int(getattr(self.settings, "vector_dimensions", 0) or 0)
        if expected_dimensions and len(vector) != expected_dimensions:
            raise _DependencyUnavailable(
                f"embedding_dimension_mismatch:{len(vector)}!={expected_dimensions}"
            )
        vector_store = getattr(self.fallback, "vector_store", None)
        if vector_store is None:
            raise _DependencyUnavailable("embedding_vector_store_unavailable")
        embedding_id = new_id("emb")
        text_hash = sha256_text(text)
        vector_store.upsert(
            embedding_id,
            text,
            {
                **dict(getattr(payload, "metadata", {}) or {}),
                "task_id": getattr(payload, "task_id", ""),
                "video_id": getattr(payload, "video_id", ""),
                "segment_id": getattr(payload, "segment_id", None),
                "scene_index": getattr(payload, "scene_index", None),
                "shot_index": getattr(payload, "shot_index", None),
                "text_hash": text_hash,
            },
            vector=vector,
        )
        return self.output_schema(
            embedding_id=embedding_id,
            vector_preview=[round(value, 8) for value in vector[:8]],
            dimensions=len(vector),
            text_hash=text_hash,
        )


__all__ = [
    "DoubaoEmbeddingAI",
    "DoubaoSummaryAI",
    "DoubaoVisionCaptionAI",
]
