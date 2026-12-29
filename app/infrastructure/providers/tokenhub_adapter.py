from __future__ import annotations

import copy
import time
from contextlib import nullcontext
from typing import Any
from urllib.parse import quote

import httpx

from app.domain.models.model_registry import (
    ModelCapabilityDefinition,
    ModelEntry,
    ModelProtocolBinding,
)
from app.domain.models.provider import ProviderRequest, ProviderResponse
from app.core.observability.tracing import outgoing_trace_headers
from app.infrastructure.providers.base import ProviderConfigError, ProviderFailure
from app.infrastructure.providers.parameter_validation import (
    CapabilityParameterError,
    validate_capability_parameters,
)
from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter


_SUCCESS_STATUSES = {
    "success",
    "succeed",
    "succeeded",
    "successful",
    "complete",
    "completed",
    "done",
    "finished",
    "ready",
}
_FAILED_STATUSES = {
    "failed",
    "failure",
    "error",
    "errored",
    "cancelled",
    "canceled",
    "expired",
    "timeout",
    "timed_out",
}
_FAILED_TASK_STATUSES = {"fail", "failed", "failure", "error", "cancelled", "canceled"}
_PENDING_TASK_STATUSES = {"pending", "queued", "processing", "running", "polling", "submitted"}

_TASK_ID_KEYS = ("task_id", "taskid", "taskId".casefold(), "video_id", "videoid", "videoId".casefold(), "id")

_STATUS_KEYS = ("task_status", "taskstatus", "status", "state")


def _camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _str_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text or None


def _media_url(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        for key in (
            "url", "imageUrl", "image_url", "videoUrl", "video_url",
            "audioUrl", "audio_url", "sampleUrl", "sample_url", "img_id",
            "uri", "src",
        ):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


def _media_urls(value: Any) -> list[str]:
    urls: list[str] = []
    items = value if isinstance(value, (list, tuple)) else [value]
    for item in items:
        url = _media_url(item)
        if url and url not in urls:
            urls.append(url)
    return urls


def _lookup_sources(name: str, sources: list[dict[str, Any]]) -> Any:
    names = {name, _camel(name)}
    for source in sources:
        if not isinstance(source, dict):
            continue
        for candidate in names:
            if candidate in source and source[candidate] is not None:
                return source[candidate]
    return None


def _lookup_options(name: str, sources: list[dict[str, Any]]) -> Any:
    names = {name, _camel(name)}
    for source in sources:
        if not isinstance(source, dict):
            continue
        options = source.get("options")
        if isinstance(options, dict):
            for candidate in names:
                if candidate in options and options[candidate] is not None:
                    return options[candidate]
    return None


def _collect_urls(node: Any, out: list[str]) -> None:
    if isinstance(node, str):
        value = node.strip()
        if value.startswith(("http://", "https://")) and value not in out:
            out.append(value)
    elif isinstance(node, list):
        for item in node:
            _collect_urls(item, out)
    elif isinstance(node, dict):
        for value in node.values():
            _collect_urls(value, out)


def _find_key(node: Any, names: tuple[str, ...], *, recursive: bool = True) -> Any:
    if isinstance(node, (list, tuple)):
        if not recursive:
            return None
        for item in node:
            found = _find_key(item, names, recursive=True)
            if found is not None:
                return found
        return None
    if not isinstance(node, dict):
        return None
    wanted = {name.casefold() for name in names}
    for key, value in node.items():
        if str(key).casefold() in wanted and _str_value(value):
            return value
    if recursive:
        for value in node.values():
            found = _find_key(value, names, recursive=True)
            if found is not None:
                return found
    return None


def _task_id(data: Any) -> str | None:
    found = _find_key(data, _TASK_ID_KEYS)
    if found is None:
        return None
    return _str_value(found)


def _task_status(data: Any) -> str:
    value = _find_key(data, _STATUS_KEYS)
    return (str(value).strip().casefold() if value is not None else "")


def _query_task_status(data: Any, binding: ModelProtocolBinding) -> str:
    """Normalize vendor task-query statuses without changing string-status APIs."""
    status = _task_status(data)
    suffix = str(getattr(binding, "task_query_suffix", "") or "").casefold()
    if "/pixverse/tasks/" in suffix and status in {"1", "5", "6", "7", "8"}:
        # PixVerse query responses use Resp.status: 1 success, 5 running,
        # 6 deleted, 7 moderation failure, 8 generation failure.
        return {"1": "succeeded", "5": "running"}.get(status, "failed")
    return status


def _render_query_body(template: Any, *, task_id: str, model: str) -> Any:
    if isinstance(template, dict):
        return {key: _render_query_body(value, task_id=task_id, model=model) for key, value in template.items()}
    if isinstance(template, list):
        return [_render_query_body(value, task_id=task_id, model=model) for value in template]
    if isinstance(template, str):
        if template in {"{task_id:int}", "{task_id:number}"}:
            try:
                return int(task_id)
            except (TypeError, ValueError):
                return task_id
        return template.replace("{task_id}", task_id).replace("{model}", model)
    return template


def _chat_completion_content(data: Any) -> str:
    """Read assistant content from OpenAI-compatible choices without treating reasoning text as the answer."""
    if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
        return ""
    for choice in data["choices"]:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message")
        if isinstance(message, dict):
            value = message.get("content")
            if isinstance(value, str) and value.strip():
                return value
        value = choice.get("text")
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _describe_response(data: Any, *, request: ProviderRequest, started: float) -> ProviderResponse | None:
    urls: list[str] = []
    content = _chat_completion_content(data)
    if not content:
        _collect_urls(data, urls)
    if urls:
        content = "\n".join(urls)
    elif not content:
        for key in ("content", "text", "output_text", "output"):
            value = _find_key(data, (key,))
            if isinstance(value, str) and value.strip():
                content = value
                break
    if not content:
        return None
    artifact_uri = urls[0] if urls else f"provider://{request.provider}/{request.task_id}"
    usage = data.get("usage") if isinstance(data, dict) and isinstance(data.get("usage"), dict) else {}
    return ProviderResponse(
        content=content,
        artifact_uri=artifact_uri,
        provider=request.provider,
        model_version=str((data.get("model") if isinstance(data, dict) else None) or request.model),
        metadata={
            "provider_status": "ok",
            "degraded": False,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "usage": usage,
        },
    )


class TokenHubProviderAdapter(RegistryProviderAdapter):
    """Capability-driven adapter for TokenHub image/video/audio/3D APIs.

    It uses the selected Heart capability definition and protocol binding to
    build each API's request body, and polls asynchronous TokenHub task query
    endpoints until a terminal result is returned.
    """

    def __init__(
        self,
        provider_name: str,
        registry,
        settings=None,
        *,
        client: httpx.Client | None = None,
        sleep=time.sleep,
        credential_resolver: Any = None,
    ) -> None:
        super().__init__(
            provider_name,
            registry,
            settings,
            credential_resolver=credential_resolver,
        )
        self._client = client
        self._sleep = sleep
        self.poll_interval_seconds = max(
            0, int(getattr(settings, "tokenhub_poll_interval_ms", 2_000))
        ) / 1000.0
        self.poll_timeout_seconds = max(
            1, int(getattr(settings, "tokenhub_poll_timeout_ms", 1_800_000))
        ) / 1000.0

    def _http_client(self, timeout: float) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=timeout)

    def _definition_and_binding(
        self, entry: ModelEntry, request: ProviderRequest
    ) -> tuple[ModelCapabilityDefinition, ModelProtocolBinding]:
        metadata = request.metadata or {}
        requested_code = str(metadata.get("capability_code") or "").strip()
        definitions = [item for item in entry.capability_definitions if item.enabled]
        if requested_code:
            definition = next((item for item in definitions if item.code == requested_code), None)
            if definition is None:
                raise ProviderFailure(
                    f"unknown capability code '{requested_code}' for model '{request.model}'",
                    provider=self.provider_name,
                    code="capability_not_found",
                    status_code=400,
                    retryable=False,
                    details={
                        "provider": self.provider_name,
                        "model": request.model,
                        "capability_code": requested_code,
                    },
                )
        else:
            definition = next((item for item in definitions if item.default_capability), None)
            if definition is None:
                raise ProviderFailure(
                    f"model '{request.model}' has no enabled capability definition",
                    provider=self.provider_name,
                    code="capability_not_found",
                    status_code=400,
                    retryable=False,
                    details={"provider": self.provider_name, "model": request.model},
                )
        requested_binding = str(metadata.get("binding_code") or "").strip()
        bindings = [item for item in definition.bindings if item.enabled]
        if requested_binding:
            binding = next((item for item in bindings if item.code == requested_binding), None)
            if binding is None:
                raise ProviderFailure(
                    f"unknown binding code '{requested_binding}' for capability '{definition.code}' and model '{request.model}'",
                    provider=self.provider_name,
                    code="binding_not_found",
                    status_code=400,
                    retryable=False,
                    details={
                        "provider": self.provider_name,
                        "model": request.model,
                        "capability_code": definition.code,
                        "binding_code": requested_binding,
                    },
                )
        else:
            binding = next((item for item in bindings if item.default_binding), None)
            if binding is None:
                raise ProviderFailure(
                    f"model '{request.model}' has no enabled protocol binding for capability '{definition.code}'",
                    provider=self.provider_name,
                    code="binding_not_found",
                    status_code=400,
                    retryable=False,
                    details={
                        "provider": self.provider_name,
                        "model": request.model,
                        "capability_code": definition.code,
                    },
                )
        return definition, binding

    def _build_tokenhub_body(
        self,
        request: ProviderRequest,
        definition: ModelCapabilityDefinition,
        binding: ModelProtocolBinding,
    ) -> dict[str, Any]:
        metadata = request.metadata or {}
        params = dict(request.params or {})
        capability_parameters = metadata.get("capability_parameters")
        extra = dict(capability_parameters) if isinstance(capability_parameters, dict) else {}
        sources = [params, extra]
        prompt = request.prompt
        max_prompt_characters = None
        if isinstance(binding.capability, dict):
            max_prompt_characters = binding.capability.get("maxPromptCharacters")
        if (
            isinstance(max_prompt_characters, (int, float))
            and not isinstance(max_prompt_characters, bool)
            and max_prompt_characters > 0
            and len(prompt) > int(max_prompt_characters)
        ):
            raise ProviderFailure(
                "prompt exceeds the model capability limit "
                f"({len(prompt)} > {int(max_prompt_characters)} characters)",
                provider=self.provider_name,
                code="prompt_too_long",
                status_code=422,
                retryable=False,
                details={
                    "model": request.model,
                    "max_prompt_characters": int(max_prompt_characters),
                    "actual_characters": len(prompt),
                },
            )
        binding_capability = binding.capability if isinstance(binding.capability, dict) else {}
        tokenhub_api = str(binding_capability.get("tokenhubApi") or "").strip().casefold()
        kling_video_api = tokenhub_api.startswith("wand/kling/")
        kling_image_api = tokenhub_api.startswith("wand/kling-image/")
        managed_options = kling_video_api or kling_image_api or tokenhub_api == "wand/vega-videos/tasks"

        def lookup(*names: str) -> Any:
            # Explicit RightHand capability parameters outrank prompt-derived
            # harness params (parsed/default aspect ratio, selected default
            # resolution, prompt audio intent, ...). Within one tier the
            # top-level field outranks the nested options bag. This applies
            # to every lookup (ratio/aspect_ratio, duration, resolution,
            # negative_prompt, audio/generate_audio_switch, quality, ...).
            for source in (extra, params):
                for name in names:
                    direct = _lookup_sources(name, [source])
                    if direct is not None:
                        return direct
                for name in names:
                    nested = _lookup_options(name, [source])
                    if nested is not None:
                        return nested
            return None

        def urls_for(*names: str) -> list[str]:
            for name in names:
                urls = _media_urls(lookup(name))
                if urls:
                    return urls
            return []

        def reference_images() -> list[str]:
            urls = urls_for(
                "referenceImages", "reference_images", "image_references", "images", "image_list",
                "imageList", "imageUrls", "image_urls",
                "referenceImageUrls", "reference_image_urls",
            )
            if urls:
                return urls
            return urls_for(
                "referenceImageUrl", "reference_image_url", "referenceImage", "reference_image"
            )

        def all_image_urls() -> list[str]:
            urls = list(reference_images())
            for name in ("imageUrl", "image_url", "image", "imageList", "image_list", "image_references", "images"):
                for url in _media_urls(lookup(name)):
                    if url not in urls:
                        urls.append(url)
            return urls

        def reference_videos() -> list[str]:
            urls = urls_for(
                "referenceVideos", "reference_videos", "video_references", "videos", "videoUrls",
                "video_urls", "referenceVideoUrls", "reference_video_urls",
            )
            if urls:
                return urls
            return urls_for(
                "referenceVideoUrl", "reference_video_url", "videoUrl", "video_url", "video"
            )

        def reference_audios() -> list[str]:
            urls = urls_for(
                "referenceAudios", "reference_audios", "audio_references", "audios", "audioUrls",
                "audio_urls", "referenceAudioUrls", "reference_audio_urls",
            )
            if urls:
                return urls
            return urls_for("referenceAudioUrl", "reference_audio_url", "audioUrl", "audio_url")

        def reference_meta(*names: str) -> dict[str, dict[str, Any]]:
            """Collect optional named-reference metadata keyed by the media URL."""
            meta: dict[str, dict[str, Any]] = {}

            def scan(value: Any) -> None:
                if isinstance(value, (list, tuple)):
                    for item in value:
                        scan(item)
                    return
                if not isinstance(value, dict):
                    return
                url = _media_url(value)
                if not url:
                    return
                item_meta: dict[str, Any] = {}
                ref_name = _str_value(value.get("ref_name") or value.get("refName"))
                if ref_name:
                    item_meta["ref_name"] = ref_name
                kind = _str_value(value.get("type"))
                if kind in {"subject", "background"}:
                    item_meta["type"] = kind
                if item_meta:
                    meta[url] = item_meta

            for name in names:
                for source in sources:
                    if not isinstance(source, dict):
                        continue
                    containers = [source]
                    source_options = source.get("options")
                    if isinstance(source_options, dict):
                        containers.append(source_options)
                    for container in containers:
                        for key in (name, _camel(name)):
                            if key in container and container[key] is not None:
                                scan(container[key])
            return meta

        def normalized_vidu_subjects(raw: Any) -> list[dict[str, Any]] | None:
            """Vidu subjects are objects {name, images?, videos?, voice_id?}.

            Plain string arrays keep the historical canvas shape and are handled by
            the caller as top-level images (official reference mode 2).
            """
            if raw is None:
                return None
            items = list(raw) if isinstance(raw, (list, tuple)) else [raw]
            if not items:
                return None
            if all(isinstance(item, str) for item in items):
                return None
            subjects: list[dict[str, Any]] = []
            for index, item in enumerate(items, start=1):
                if isinstance(item, str):
                    url = _media_url(item)
                    if url:
                        subjects.append({"name": f"subject{index}", "images": [url]})
                    continue
                if not isinstance(item, dict):
                    continue
                subject: dict[str, Any] = {}
                name = _str_value(item.get("name") or item.get("id"))
                if name:
                    subject["name"] = name
                images = _media_urls(
                    item.get("images") or item.get("image") or item.get("imageUrls") or item.get("image_urls")
                )
                if images:
                    subject["images"] = images
                videos = _media_urls(
                    item.get("videos") or item.get("video") or item.get("videoUrls") or item.get("video_urls")
                )
                if videos:
                    subject["videos"] = videos
                voice_id = _str_value(item.get("voice_id") or item.get("voiceId"))
                if voice_id:
                    subject["voice_id"] = voice_id
                if "name" in subject and ("images" in subject or "videos" in subject or "voice_id" in subject):
                    subjects.append(subject)
            return subjects or None

        def normalized_logo_param() -> dict[str, Any] | None:
            """Normalize TokenHub YT LogoParam (snake_case) into the official shape."""
            raw = lookup("logo_param", "logoParam")
            if not isinstance(raw, dict):
                return None
            logo: dict[str, Any] = {}
            for key in ("logo_url", "logoUrl", "LogoUrl"):
                value = _str_value(raw.get(key))
                if value:
                    logo["logo_url"] = value
                    break
            for key in ("logo_image", "logoImage", "LogoImage"):
                value = _str_value(raw.get(key))
                if value:
                    logo["logo_image"] = value
                    break
            rect: dict[str, Any] | None = None
            for key in ("logo_rect", "logoRect", "LogoRect"):
                candidate = raw.get(key)
                if isinstance(candidate, dict):
                    rect = candidate
                    break
            if isinstance(rect, dict):
                normalized_rect: dict[str, int] = {}
                for keys, target in (
                    (("x", "X"), "x"),
                    (("y", "Y"), "y"),
                    (("width", "Width"), "width"),
                    (("height", "Height"), "height"),
                ):
                    for key in keys:
                        if key not in rect:
                            continue
                        candidate = rect.get(key)
                        if isinstance(candidate, bool):
                            break
                        if isinstance(candidate, (int, float)) and float(candidate).is_integer():
                            normalized_rect[target] = int(candidate)
                        elif isinstance(candidate, str) and candidate.strip().lstrip("-").isdigit():
                            normalized_rect[target] = int(candidate.strip())
                        break
                if normalized_rect:
                    logo["logo_rect"] = normalized_rect
            return logo or None

        def validate_yt_humanactor_audio() -> None:
            """Fail fast with a readable 400 when YT reference audio metadata is invalid."""
            if str(request.model or "").casefold() != "yt-video-humanactor":
                return

            def invalid(message: str) -> None:
                raise ProviderFailure(
                    message,
                    provider=self.provider_name,
                    code="provider_invalid_request",
                    status_code=400,
                    retryable=False,
                )

            audio = _media_url(lookup("audio_url", "audioUrl"))
            if not audio:
                urls = reference_audios()
                audio = urls[0] if urls else None
            if not audio:
                invalid("YT HumanActor requires an audio_url")
            path = audio.split("?", 1)[0].casefold()
            if path.startswith("data:"):
                if not (path.startswith("data:audio/mpeg") or path.startswith("data:audio/mp3") or path.startswith("data:audio/wav")):
                    invalid("YT HumanActor audio must be MP3 or WAV")
            elif "." in path.rsplit("/", 1)[-1]:
                extension = path.rsplit(".", 1)[-1]
                if extension not in {"mp3", "wav"}:
                    invalid("YT HumanActor audio must be MP3 or WAV")
            entries = lookup("referenceAudios", "reference_audios", "audios", "audioUrls", "audio_urls")
            candidates = entries if isinstance(entries, (list, tuple)) else [entries]
            for entry in candidates:
                if not isinstance(entry, dict):
                    continue
                entry_url = _media_url(entry)
                if not entry_url or entry_url != audio:
                    continue
                audio_format = _str_value(entry.get("format"))
                if audio_format and audio_format.casefold() not in {"mp3", "wav"}:
                    invalid("YT HumanActor audio must be MP3 or WAV")
                duration_ms = entry.get("durationMs")
                if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
                    if duration_ms < 2_000 or duration_ms > 60_000:
                        invalid("YT HumanActor audio duration must be between 2 and 60 seconds")
                size = entry.get("fileSize") or entry.get("sizeBytes")
                if isinstance(size, (int, float)) and not isinstance(size, bool) and size > 10 * 1024 * 1024:
                    invalid("YT HumanActor audio must not exceed 10MB")
                break

        def frame_url(names: tuple[str, ...]) -> str | None:
            for name in names:
                url = _media_url(lookup(name))
                if url:
                    return url
            return None

        def first_frame_url() -> str | None:
            url = frame_url(
                (
                    "firstFrameUrl", "first_frame_url", "firstFrameImageUrl",
                    "first_frame_image_url", "firstFrameImage", "first_frame_image",
                    "firstFrameImg", "first_frame_img", "first_frame",
                )
            )
            if url:
                return url
            for name in ("imageUrl", "image_url", "image"):
                url = _media_url(lookup(name))
                if url:
                    return url
            return None

        def last_frame_url() -> str | None:
            return frame_url(
                (
                    "lastFrameUrl", "last_frame_url", "lastFrameImageUrl",
                    "last_frame_image_url", "lastFrameImage", "last_frame_image",
                    "lastFrameImg", "last_frame_img", "last_frame",
                )
            )

        def middle_frame_url() -> str | None:
            return frame_url(
                (
                    "middleFrameUrl", "middle_frame_url", "middleFrameImageUrl",
                    "middle_frame_image_url", "middleFrameImage", "middle_frame_image",
                    "middleFrameImg", "middle_frame_img", "middle_frame",
                )
            )

        def vendor_options() -> dict[str, Any] | None:
            declared = {str(item.get("name") or "") for item in definition.parameters}
            bag_keys = (declared - {"options"}) | {
                "referenceImages", "referenceVideos", "referenceAudios",
                "capabilityCode", "modelName", "model_name",
            }
            if kling_image_api:
                allowed = {"watermark_info"}
            elif kling_video_api:
                allowed = {"external_task_id", "watermark_info"}
            else:
                allowed = {"return_last_frame"}
            merged: dict[str, Any] = {}
            # RightHand keeps canvas parameters in request.options; the optional
            # nested options object is the dedicated vendor options bag.
            containers: list[Any] = []
            if isinstance(params.get("options"), dict):
                containers.append(params["options"])
            if isinstance(extra.get("options"), dict):
                containers.append(extra["options"])
            nested = _lookup_options("options", [extra, params])
            for container in containers:
                for key, value in container.items():
                    if key in allowed and value is not None:
                        merged[key] = copy.deepcopy(value)
            if isinstance(nested, dict):
                unknown = sorted(set(nested) - allowed)
                if unknown:
                    raise ProviderFailure(
                        "Unsupported vendor options: " + ", ".join(unknown),
                        provider=self.provider_name,
                        code="provider_invalid_request",
                        status_code=400,
                        retryable=False,
                    )
                for key, value in nested.items():
                    if value is not None:
                        merged[key] = copy.deepcopy(value)
            return merged or None

        def chat_style_content() -> list[dict[str, Any]]:
            blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            first = first_frame_url()
            last = last_frame_url()
            if first:
                blocks.append(
                    {"type": "image_url", "image_url": {"url": first}, "role": "first_frame"}
                )
            if last:
                blocks.append(
                    {"type": "image_url", "image_url": {"url": last}, "role": "last_frame"}
                )
            for url in reference_images():
                if url in {first, last}:
                    continue
                blocks.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": url},
                        "role": "reference_image",
                    }
                )
            for url in reference_videos():
                blocks.append(
                    {"type": "video_url", "video_url": {"url": url}, "role": "reference_video"}
                )
            for url in reference_audios():
                blocks.append(
                    {"type": "audio_url", "audio_url": {"url": url}, "role": "reference_audio"}
                )
            return blocks

        def kling_video_contents(mode: str) -> list[dict[str, Any]]:
            blocks: list[dict[str, Any]] = [{"type": "prompt", "text": prompt}]
            first = first_frame_url()
            last = last_frame_url()
            middle = middle_frame_url()
            remaining = [
                url for url in reference_images() if url not in {first, middle, last}
            ]
            if mode == "image_to_video":
                if first is None and remaining:
                    first = remaining.pop(0)
                if last is None and remaining:
                    last = remaining.pop(0)
            for block_type, url in (
                ("first_frame", first),
                ("middle_frame", middle),
                ("last_frame", last),
            ):
                if url:
                    blocks.append({"type": block_type, "url": url})
            if mode == "omni":
                for url in remaining:
                    blocks.append({"type": "refer_image", "url": url})
                base_videos = urls_for(
                    "baseVideoUrl", "base_video_url", "baseVideos", "base_videos"
                )
                feature_videos = urls_for(
                    "featureVideoUrl", "feature_video_url", "featureVideos", "feature_videos"
                )
                for url in reference_videos():
                    if url not in base_videos and url not in feature_videos:
                        feature_videos.append(url)
                for url in base_videos:
                    blocks.append({"type": "base_video", "url": url})
                for url in feature_videos:
                    blocks.append({"type": "feature_video", "url": url})
            return blocks

        def kling_motion_contents() -> list[dict[str, Any]]:
            blocks: list[dict[str, Any]] = [{"type": "prompt", "text": prompt}]
            image = first_frame_url()
            if image is None:
                images = reference_images()
                image = images[0] if images else None
            if image:
                blocks.append({"type": "image", "url": image})
            videos = reference_videos()
            if videos:
                blocks.append({"type": "video", "url": videos[0]})
            return blocks

        def kling_image_contents(long_image: bool) -> list[dict[str, Any]]:
            blocks: list[dict[str, Any]] = [{"type": "prompt", "text": prompt}]
            reference_type = "refer_image"
            if long_image:
                settings = lookup("settings")
                if (
                    isinstance(settings, dict)
                    and str(settings.get("skill") or "").strip().casefold() == "webpage"
                ):
                    reference_type = "style_refer_image"
            for url in all_image_urls():
                blocks.append({"type": reference_type, "url": url})
            return blocks

        def previs_contents() -> list[dict[str, Any]]:
            blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for url in all_image_urls():
                blocks.append({"type": "image_url", "url": url})
            blender_url = _media_url(lookup("blenderUrl", "blender_url"))
            if blender_url:
                blocks.append({"type": "blender_url", "url": blender_url})
            return blocks

        def value_for(name: str) -> Any:
            if name == "prompt":
                return prompt
            if name == "options" and managed_options:
                return vendor_options()
            if name == "logo_param":
                return normalized_logo_param()
            if name == "subjects":
                return normalized_vidu_subjects(lookup("subjects"))
            if name == "image_base64":
                # Official YT rule: image_url wins when both URL and base64 are supplied.
                if _str_value(lookup("image_url", "imageUrl")) is not None:
                    return None
                return _str_value(lookup("image_base64", "imageBase64"))
            if name == "images" and tokenhub_api == "wand/vidu/reference-to-video":
                if normalized_vidu_subjects(lookup("subjects")) is not None:
                    return None
                urls = all_image_urls()
                raw_subjects = lookup("subjects")
                if isinstance(raw_subjects, (list, tuple)) and raw_subjects and all(
                    isinstance(item, str) for item in raw_subjects
                ):
                    for url in _media_urls(raw_subjects):
                        if url not in urls:
                            urls.append(url)
                return urls or None
            if name == "images" and tokenhub_api == "wand/vidu/start-end-to-video":
                explicit = _media_urls(lookup("images"))
                if len(explicit) >= 2:
                    return explicit
                first = first_frame_url()
                last = last_frame_url()
                if first and last and first != last:
                    return [first, last]
            if name == "videos" and tokenhub_api == "wand/vidu/reference-to-video":
                if normalized_vidu_subjects(lookup("subjects")) is not None:
                    return None
            if name in {"audio", "generate_audio", "generate_audio_switch"}:
                value = lookup(name)
                for alias in ("audio", "generate_audio", "generate_audio_switch"):
                    if value is None:
                        value = lookup(alias)
                if isinstance(value, dict) and "enabled" in value:
                    return value.get("enabled")
                return value
            if name not in {"image_references", "video_references", "audio_references"}:
                direct = lookup(name)
                if direct is not None:
                    return direct
            if name == "text":
                return _str_value(lookup("ttsText")) or prompt
            if name == "lyrics":
                return prompt
            if name == "preview_text":
                return prompt
            if name == "ratio":
                return lookup("aspect_ratio", "aspectRatio", "ratio")
            if name == "duration":
                provided = lookup("duration")
                if provided is not None:
                    return provided
                duration_seconds = lookup("durationSeconds", "duration_seconds")
                if duration_seconds is not None:
                    return duration_seconds
                duration_ms = lookup("duration_ms")
                if isinstance(duration_ms, (int, float)) and duration_ms > 0:
                    return duration_ms / 1000.0
                return None
            if name == "messages":
                content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                for url in all_image_urls():
                    content.append({"type": "image_url", "image_url": {"url": url}})
                return [{"role": "user", "content": content}]
            if name == "input":
                if tokenhub_api == "wand/vega-images/generations":
                    urls = all_image_urls()
                    if urls:
                        return [
                            {
                                "content": [
                                    {"type": "input_image", "image_url": url}
                                    for url in urls
                                ]
                            }
                        ]
                return None
            if name == "content":
                return chat_style_content()
            if name == "contents":
                if tokenhub_api == "wand/kling/image-to-video":
                    return kling_video_contents("image_to_video")
                if tokenhub_api == "wand/kling/omni-video":
                    return kling_video_contents("omni")
                if tokenhub_api == "wand/kling/motion-control":
                    return kling_motion_contents()
                if tokenhub_api in {
                    "wand/kling-image/image-generation",
                    "wand/kling-image/long-image-generation",
                }:
                    return kling_image_contents(
                        long_image=tokenhub_api == "wand/kling-image/long-image-generation"
                    )
                if tokenhub_api == "wand/videos/previs":
                    return previs_contents()
                blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                for url in all_image_urls():
                    blocks.append({"type": "image_url", "image_url": {"url": url}})
                return blocks
            if name in {"image_url", "image", "first_frame_image", "first_frame_img", "first_frame"}:
                if name == "image":
                    url = _media_url(
                        lookup(
                            "image", "imageUrl", "image_url", "referenceImageUrl",
                            "reference_image_url",
                        )
                    )
                    if url:
                        return url
                else:
                    url = first_frame_url()
                    if url:
                        return url
                    url = _media_url(lookup("referenceImageUrl", "reference_image_url"))
                    if url:
                        return url
                urls = reference_images()
                return urls[0] if urls else None
            if name in {"last_frame_image", "last_frame_img", "last_frame"}:
                url = last_frame_url()
                if url:
                    return url
                urls = reference_images()
                return urls[1] if len(urls) > 1 else None
            if name in {"images", "image_list"}:
                urls = all_image_urls()
                return urls or None
            if name == "image_references":
                urls = all_image_urls()
                if urls:
                    image_meta = reference_meta(
                        "image_references", "referenceImages", "reference_images", "images",
                        "image_list", "imageList", "imageUrls", "image_urls",
                    )
                    # v7 ignores/does not receive image_references[].type; v5.6/v6.0/c1 accept it.
                    effective_model = str(getattr(binding, "upstream_model", "") or request.model or "").strip().casefold()
                    supports_image_type = effective_model != "pixverse-video-v7"
                    entries: list[dict[str, Any]] = []
                    for url in urls:
                        entry: dict[str, Any] = {"img_id": url}
                        meta = image_meta.get(url)
                        if meta:
                            if "ref_name" in meta:
                                entry["ref_name"] = meta["ref_name"]
                            if supports_image_type and "type" in meta:
                                entry["type"] = meta["type"]
                        entries.append(entry)
                    return entries
                return None
            if name == "img_id":
                first = first_frame_url()
                if first:
                    return first
                urls = reference_images()
                return urls[0] if urls else None
            if name == "video_references":
                urls = reference_videos()
                if not urls:
                    return None
                video_meta = reference_meta(
                    "video_references", "referenceVideos", "reference_videos", "videos",
                    "videoUrls", "video_urls",
                )
                return [
                    {"video_url": url, **({"ref_name": video_meta[url]["ref_name"]} if video_meta.get(url, {}).get("ref_name") else {})}
                    for url in urls
                ]
            if name == "audio_references":
                urls = reference_audios()
                if not urls:
                    return None
                audio_meta = reference_meta(
                    "audio_references", "referenceAudios", "reference_audios", "audios",
                    "audioUrls", "audio_urls",
                )
                return [
                    {"audio_url": url, **({"ref_name": audio_meta[url]["ref_name"]} if audio_meta.get(url, {}).get("ref_name") else {})}
                    for url in urls
                ]
            if name == "audio_url":
                audio = _media_url(lookup("audio_url", "audioUrl"))
                if audio:
                    return audio
                urls = reference_audios()
                return urls[0] if urls else None
            if name == "videos":
                return reference_videos() or None
            if name == "input_url":
                for key in ("inputUrl", "input_url", "audioUrl", "audio_url", "videoUrl", "fileUrl", "url"):
                    candidate = lookup(key)
                    if candidate is not None:
                        return candidate
            if name == "voice_id":
                return lookup("voiceCode", "voice_id")
            if name == "output_format":
                return lookup("audioFormat", "output_format")
            if name == "sample_rate":
                return lookup("sampleRate", "sample_rate")
            if name == "subtitle_enable":
                return lookup("enableTimestamp", "subtitle_enable")
            if name == "voice_setting":
                direct = lookup("voice_setting")
                if direct is not None:
                    return direct
                built: dict[str, Any] = {}
                for source_name, target_name in (
                    ("voiceCode", "voice_id"), ("voice_id", "voice_id"), ("speechRate", "speed"),
                    ("loudnessRate", "vol"), ("pitch", "pitch"), ("emotion", "emotion"),
                ):
                    candidate = lookup(source_name)
                    if candidate is not None:
                        built[target_name] = candidate
                if built:
                    return built
            if name == "audio_setting":
                direct = lookup("audio_setting")
                if direct is not None:
                    return direct
                built = {}
                for source_name, target_name in (("audioFormat", "format"), ("sampleRate", "sample_rate")):
                    candidate = lookup(source_name)
                    if candidate is not None:
                        built[target_name] = candidate
                if built:
                    return built
            return None

        def supplied_capability_keys() -> set[str]:
            keys: set[str] = set()
            for bag in (
                extra.get("options"),
                params.get("options"),
                extra.get("parameters"),
            ):
                if isinstance(bag, dict):
                    keys.update(str(key) for key in bag)
            for parameter_name in resolved_parameter_values:
                if extra.get(parameter_name) is not None:
                    keys.add(parameter_name)
            return {
                key for key in keys if not key.startswith("_right_hand")
            }

        # Keep the existing provider-specific readable errors ahead of the
        # generic capability schema pass (for example YT reference audio).
        validate_yt_humanactor_audio()

        resolved_parameter_values: dict[str, Any] = {}
        for parameter in definition.parameters:
            parameter_name = str(parameter.get("name") or "").strip()
            if not parameter_name or parameter_name == "model":
                continue
            try:
                resolved_parameter_values[parameter_name] = value_for(parameter_name)
            except ProviderFailure:
                raise
            except Exception:
                resolved_parameter_values[parameter_name] = None
        resolved_parameter_values["prompt"] = prompt
        resolved_parameter_values["materials"] = {
            "imageCount": len(all_image_urls())
        }
        try:
            validate_capability_parameters(
                definition,
                resolved_parameter_values,
                supplied_capability_keys(),
            )
        except CapabilityParameterError as exc:
            raise ProviderFailure(
                "invalid capability parameters: " + "; ".join(exc.errors),
                provider=self.provider_name,
                code="capability_parameter_invalid",
                status_code=400,
                retryable=False,
                details={
                    "model": request.model,
                    "capability_code": definition.code,
                    "errors": exc.errors,
                },
            ) from exc

        body: dict[str, Any] = {"model": request.model}
        for parameter in definition.parameters:
            name = str(parameter.get("name") or "").strip()
            if not name or name == "model":
                continue
            value = value_for(name)
            if value is None:
                continue
            body[name] = copy.deepcopy(value)

        fixed = getattr(binding, "fixed_parameters", None) or {}
        if isinstance(fixed, dict):
            for key, value in fixed.items():
                if key not in body:
                    body[key] = copy.deepcopy(value)
        return body

    def _query_task_once(
        self,
        client: httpx.Client,
        request: ProviderRequest,
        entry: ModelEntry,
        binding: ModelProtocolBinding,
        task_id: str,
        *,
        started: float,
    ) -> tuple[str, ProviderResponse | None]:
        base_url = self._base_url(entry) or ""
        upstream = entry.upstream
        api_key = self._api_key(entry) or ""
        headers = {"Content-Type": "application/json"}
        if upstream is not None:
            headers[upstream.auth_header or "Authorization"] = (
                f"{upstream.auth_prefix or 'Bearer '}{api_key}"
            )
            headers.update(upstream.extra_headers or {})
        headers.update(outgoing_trace_headers())
        suffix = binding.task_query_suffix.strip()
        if not suffix:
            raise ProviderFailure(
                "TokenHub async binding has no task query suffix",
                provider=self.provider_name,
                code="provider_protocol_error",
                status_code=502,
                retryable=False,
                details={"task_id": task_id, "submitted": True},
            )
        capability = binding.capability or {}
        method = str(capability.get("taskQueryMethod") or "GET").upper()
        template = capability.get("taskQueryBodyTemplate")
        path = suffix.replace("{task_id}", quote(task_id, safe=""))
        url = f"{base_url}{path}"
        if method == "POST":
            body = _render_query_body(template or {"task_id": "{task_id}"}, task_id=task_id, model=request.model)
            response = client.post(url, headers=headers, json=body)
        else:
            response = client.get(url, headers=headers)
        if response.status_code >= 400:
            http_status = response.status_code
            if http_status in {401, 403}:
                code = "provider_auth_error"
                retryable = False
            elif http_status in {408, 429} or http_status >= 500:
                code = "provider_http_error"
                retryable = True
            else:
                code = "provider_http_error"
                retryable = False
            raise ProviderFailure(
                f"{self.provider_name} task query HTTP status {http_status}",
                provider=self.provider_name,
                code=code,
                status_code=502,
                retryable=retryable,
                details={
                    "http_status": http_status,
                    "task_id": task_id,
                    "submitted": True,
                },
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderFailure(
                "TokenHub task query returned non-JSON",
                provider=self.provider_name,
                code="provider_protocol_error",
                status_code=502,
                retryable=False,
                details={"task_id": task_id, "submitted": True},
            ) from exc
        status = _query_task_status(data, binding)
        if status in _SUCCESS_STATUSES:
            result = _describe_response(data, request=request, started=started)
            if result is not None:
                result.metadata["provider_task_id"] = task_id
                result.metadata["remote_status"] = status
                return "success", result
            raise ProviderFailure(
                "TokenHub task succeeded without a result",
                provider=self.provider_name,
                code="provider_protocol_error",
                status_code=502,
                retryable=False,
                details={"task_id": task_id, "status": status, "submitted": True},
            )
        if status in _FAILED_STATUSES:
            raise ProviderFailure(
                f"TokenHub task failed: {status}",
                provider=self.provider_name,
                code="provider_job_failed",
                status_code=502,
                retryable=False,
                details={"task_id": task_id, "status": status, "submitted": True},
            )
        return "pending", None

    def _poll_timeout_failure(
        self, *, task_id: str, attempts: int, status: str
    ) -> ProviderFailure:
        return ProviderFailure(
            "TokenHub task polling timed out",
            provider=self.provider_name,
            code="provider_timeout",
            status_code=504,
            failure_mode="provider_timeout",
            retryable=True,
            details={
                "task_id": task_id,
                "attempts": attempts,
                "status": status or "unknown",
                "submitted": True,
            },
        )

    def _poll_task(
        self,
        client: httpx.Client,
        request: ProviderRequest,
        entry: ModelEntry,
        binding: ModelProtocolBinding,
        task_id: str,
        *,
        started: float,
    ) -> ProviderResponse:
        deadline = time.monotonic() + self.poll_timeout_seconds
        attempts = 0
        status = ""
        backoff = max(self.poll_interval_seconds, 0.5)
        while True:
            attempts += 1
            try:
                status, result = self._query_task_once(
                    client, request, entry, binding, task_id, started=started
                )
            except ProviderFailure as exc:
                if not exc.retryable:
                    raise
                if time.monotonic() >= deadline:
                    raise self._poll_timeout_failure(
                        task_id=task_id,
                        attempts=attempts,
                        status=exc.code or status,
                    ) from exc
                self._sleep(min(backoff, max(0.0, deadline - time.monotonic())))
                backoff = min(backoff * 2, 30.0)
                continue
            except httpx.TimeoutException as exc:
                if time.monotonic() >= deadline:
                    raise self._poll_timeout_failure(
                        task_id=task_id, attempts=attempts, status=status or "timeout"
                    ) from exc
                self._sleep(min(backoff, max(0.0, deadline - time.monotonic())))
                backoff = min(backoff * 2, 30.0)
                continue
            except httpx.RequestError as exc:
                if time.monotonic() >= deadline:
                    raise self._poll_timeout_failure(
                        task_id=task_id, attempts=attempts, status=status or "unavailable"
                    ) from exc
                self._sleep(min(backoff, max(0.0, deadline - time.monotonic())))
                backoff = min(backoff * 2, 30.0)
                continue
            if result is not None:
                result.metadata["poll_attempts"] = attempts
                return result
            if time.monotonic() >= deadline:
                raise self._poll_timeout_failure(
                    task_id=task_id,
                    attempts=attempts,
                    status=status,
                )
            if self.poll_interval_seconds:
                self._sleep(min(self.poll_interval_seconds, max(0.0, deadline - time.monotonic())))
            backoff = max(self.poll_interval_seconds, 0.5)

    def query_task(
        self, request: ProviderRequest, provider_task_id: str
    ) -> ProviderResponse | None:
        entry = self._require_entry(request.model)
        if entry.upstream is None:
            raise ProviderConfigError("registry provider has no upstream configuration", provider=self.provider_name)
        api_key = self._api_key(entry)
        base_url = self._base_url(entry)
        if not api_key or not base_url:
            raise ProviderConfigError("registry provider is not configured", provider=self.provider_name)
        definition, binding = self._definition_and_binding(entry, request)
        timeout = float(entry.upstream.timeout_seconds)
        started = time.perf_counter()
        client_context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout)
        try:
            with client_context as client:
                status, result = self._query_task_once(
                    client, request, entry, binding, provider_task_id, started=started
                )
                if result is None:
                    return None
                result.metadata["poll_attempts"] = 1
                return result
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "provider task query timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
                retryable=True,
                details={"task_id": provider_task_id, "submitted": True},
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "provider task query failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
                retryable=True,
                details={"task_id": provider_task_id, "submitted": True},
            ) from exc

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        entry = self._require_entry(request.model)
        if entry.upstream is None:
            raise ProviderConfigError("registry provider has no upstream configuration", provider=self.provider_name)
        api_key = self._api_key(entry)
        base_url = self._base_url(entry)
        if not api_key or not base_url:
            raise ProviderConfigError("registry provider is not configured", provider=self.provider_name)
        options = dict(request.metadata.get("orchestration_options") or {})
        protocol = str(options.get("right_hand_protocol") or "")
        suffix = str(options.get("right_hand_api_suffix") or "").strip()
        if not suffix:
            suffix = "/chat/completions" if "chat" in protocol.casefold() or not protocol else ""
        if not suffix.startswith("/"):
            suffix = "/" + suffix
        url = base_url.rstrip("/") + suffix
        definition, binding = self._definition_and_binding(entry, request)
        is_tokenhub_protocol = protocol.casefold().startswith("tokenhub-")
        if is_tokenhub_protocol:
            body = self._build_tokenhub_body(request, definition, binding)
        else:
            body = self._payload(request, protocol)
        upstream = entry.upstream
        headers = {"Content-Type": "application/json"}
        if upstream.auth_query_param:
            url = f"{url}?{upstream.auth_query_param}={api_key}"
        else:
            headers[upstream.auth_header or "Authorization"] = (
                f"{upstream.auth_prefix or 'Bearer '}{api_key}"
            )
        headers.update(upstream.extra_headers or {})
        headers.update(outgoing_trace_headers())
        timeout = float(upstream.timeout_seconds)
        started = time.perf_counter()
        client_context = nullcontext(self._client) if self._client is not None else httpx.Client(timeout=timeout)
        try:
            with client_context as client:
                response = client.post(url, headers=headers, json=body)
                if response.status_code >= 400:
                    raise ProviderFailure(
                        f"{self.provider_name} HTTP status {response.status_code}",
                        provider=self.provider_name,
                        code="provider_http_error",
                        status_code=502,
                        failure_mode="provider_http_error",
                        retryable=response.status_code >= 500,
                    )
                try:
                    data = response.json()
                except ValueError as exc:
                    raise ProviderFailure(
                        "provider response is not JSON",
                        provider=self.provider_name,
                        code="provider_protocol_error",
                        retryable=False,
                    ) from exc
                capability = binding.capability or {}
                is_async = is_tokenhub_protocol and bool(
                    binding.task_query_suffix and capability.get("sync") is False
                )
                if is_async:
                    task_id = _task_id(data)
                    if task_id is None:
                        raise ProviderFailure(
                            "TokenHub async submit response has no task id",
                            provider=self.provider_name,
                            code="provider_protocol_error",
                            status_code=502,
                            retryable=False,
                        )
                    if bool(request.metadata.get("defer_polling")):
                        return ProviderResponse(
                            content="",
                            artifact_uri="",
                            provider=request.provider,
                            model_version=request.model,
                            metadata={
                                "pending": True,
                                "provider_task_id": task_id,
                                "remote_status": _task_status(data) or "processing",
                                "provider_status": "polling",
                                "degraded": False,
                                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                            },
                        )
                    return self._poll_task(client, request, entry, binding, task_id, started=started)
                result = _describe_response(data, request=request, started=started)
                if result is None:
                    raise ProviderFailure(
                        "provider response has no content",
                        provider=self.provider_name,
                        code="provider_protocol_error",
                        failure_mode="provider_protocol_error",
                        retryable=False,
                    )
                return result
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "provider request timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "provider request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
                retryable=True,
            ) from exc


__all__ = ["TokenHubProviderAdapter"]
