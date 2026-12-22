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
from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter


_SUCCESS_STATUSES = {
    "success",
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

_TASK_ID_KEYS = ("task_id", "taskid", "taskId".casefold(), "id")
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
    ) -> tuple[ModelCapabilityDefinition | None, ModelProtocolBinding | None]:
        metadata = request.metadata or {}
        requested_code = str(metadata.get("capability_code") or "").strip()
        definitions = [item for item in entry.capability_definitions if item.enabled]
        definition = None
        if requested_code:
            definition = next((item for item in definitions if item.code == requested_code), None)
        if definition is None:
            definition = next((item for item in definitions if item.default_capability), None)
        if definition is None and definitions:
            definition = definitions[0]
        if definition is None:
            return None, None
        requested_binding = str(metadata.get("binding_code") or "").strip()
        bindings = [item for item in definition.bindings if item.enabled]
        binding = None
        if requested_binding:
            binding = next((item for item in bindings if item.code == requested_binding), None)
        if binding is None:
            binding = next((item for item in bindings if item.default_binding), None)
        if binding is None and bindings:
            binding = bindings[0]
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
        def value_for(name: str) -> Any:
            if name == "prompt":
                return prompt
            direct = _lookup_sources(name, sources)
            if direct is None:
                direct = _lookup_options(name, sources)
            if direct is not None:
                return direct
            if name == "prompt":
                return prompt
            if name == "text":
                return _str_value(extra.get("ttsText")) or prompt
            if name == "lyrics":
                return prompt
            if name == "preview_text":
                return prompt
            if name == "ratio":
                return _lookup_sources("aspect_ratio", sources) or _lookup_sources("aspectRatio", sources)
            if name == "duration":
                provided = _lookup_sources("duration", sources)
                if provided is not None:
                    return provided
                duration_seconds = _lookup_sources("durationSeconds", sources) or _lookup_sources(
                    "duration_seconds", sources
                )
                if duration_seconds is not None:
                    return duration_seconds
                duration_ms = _lookup_sources("duration_ms", sources)
                if isinstance(duration_ms, (int, float)) and duration_ms > 0:
                    return duration_ms / 1000.0
                return None
            if name in {"content", "contents"}:
                direct = _lookup_sources(name, sources)
                if direct is not None:
                    return direct
                blocks: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
                for key in (
                    "imageUrl", "image_url", "referenceImageUrl", "reference_image_url",
                    "firstFrameUrl", "first_frame_url", "first_frame_image", "first_frame_img",
                ):
                    candidate = _first_direct(key, sources)
                    if isinstance(candidate, str) and candidate.strip():
                        blocks.append({"type": "image_url", "image_url": {"url": candidate}})
                        break
                return blocks
            if name == "messages":
                direct = _lookup_sources("messages", sources)
                if direct is not None:
                    return direct
                return [{"role": "user", "content": [{"type": "text", "text": prompt}]}]
            if name in {"image_url", "image", "first_frame_image", "first_frame_img"}:
                for key in (name, "imageUrl", "image_url", "referenceImageUrl", "reference_image_url", "firstFrameUrl"):
                    candidate = _first_direct(key, sources)
                    if candidate is not None:
                        return candidate
            if name in {"last_frame_image", "last_frame_img"}:
                for key in (name, "lastFrameUrl", "last_frame_url", "lastFrameImage", "last_frame_image"):
                    candidate = _first_direct(key, sources)
                    if candidate is not None:
                        return candidate
            if name in {"images", "image_list"}:
                direct = _lookup_sources(name, sources)
                if direct is not None:
                    values = direct if isinstance(direct, list) else [direct]
                    return values
                candidates: list[Any] = []
                for key in ("imageUrl", "image_url", "referenceImageUrl", "reference_image_url", "first_frame_image", "first_frame_img"):
                    candidate = _first_direct(key, sources)
                    if isinstance(candidate, str) and candidate.strip():
                        candidates.append(candidate)
                return candidates or None
            if name == "input_url":
                for key in ("inputUrl", "input_url", "audioUrl", "audio_url", "videoUrl", "fileUrl", "url"):
                    candidate = _first_direct(key, sources)
                    if candidate is not None:
                        return candidate
            if name == "audio":
                value = _lookup_sources("audio", sources)
                if isinstance(value, dict):
                    if "enabled" in value:
                        return value.get("enabled")
                return value
            if name == "voice_id":
                return _lookup_sources("voiceCode", sources) or _lookup_sources("voice_id", sources)
            if name == "output_format":
                return _lookup_sources("audioFormat", sources) or _lookup_sources("output_format", sources)
            if name == "sample_rate":
                return _lookup_sources("sampleRate", sources) or _lookup_sources("sample_rate", sources)
            if name == "subtitle_enable":
                return _lookup_sources("enableTimestamp", sources) or _lookup_sources("subtitle_enable", sources)
            if name == "voice_setting":
                direct = _lookup_sources(name, sources)
                if direct is not None:
                    return direct
                built: dict[str, Any] = {}
                for source_name, target_name in (
                    ("voiceCode", "voice_id"), ("voice_id", "voice_id"), ("speechRate", "speed"),
                    ("loudnessRate", "vol"), ("pitch", "pitch"), ("emotion", "emotion"),
                ):
                    candidate = _first_direct(source_name, sources)
                    if candidate is not None:
                        built[target_name] = candidate
                if built:
                    return built
            if name == "audio_setting":
                direct = _lookup_sources(name, sources)
                if direct is not None:
                    return direct
                built = {}
                for source_name, target_name in (("audioFormat", "format"), ("sampleRate", "sample_rate")):
                    candidate = _first_direct(source_name, sources)
                    if candidate is not None:
                        built[target_name] = candidate
                if built:
                    return built
            return None

        def _first_direct(key: str, sources_: list[dict[str, Any]]) -> Any:
            for source in sources_:
                if isinstance(source, dict) and source.get(key) is not None:
                    return source.get(key)
                if isinstance(source, dict) and isinstance(source.get("options"), dict):
                    nested = source["options"].get(key)
                    if nested is not None:
                        return nested
            return None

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
            raise ProviderFailure(
                f"{self.provider_name} task query HTTP status {response.status_code}",
                provider=self.provider_name,
                code="provider_http_error",
                status_code=502,
                retryable=response.status_code >= 500,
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
            ) from exc
        status = _task_status(data)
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
                details={"task_id": task_id, "status": status},
            )
        if status in _FAILED_STATUSES:
            raise ProviderFailure(
                f"TokenHub task failed: {status}",
                provider=self.provider_name,
                code="provider_job_failed",
                status_code=502,
                retryable=False,
                details={"task_id": task_id, "status": status},
            )
        return "pending", None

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
        while True:
            attempts += 1
            status, result = self._query_task_once(
                client, request, entry, binding, task_id, started=started
            )
            if result is not None:
                result.metadata["poll_attempts"] = attempts
                return result
            if time.monotonic() >= deadline:
                raise ProviderFailure(
                    "TokenHub task polling timed out",
                    provider=self.provider_name,
                    code="provider_timeout",
                    status_code=504,
                    retryable=True,
                    details={"task_id": task_id, "attempts": attempts, "status": status},
                )
            if self.poll_interval_seconds:
                self._sleep(min(self.poll_interval_seconds, max(0.0, deadline - time.monotonic())))

    def query_task(
        self, request: ProviderRequest, provider_task_id: str
    ) -> ProviderResponse | None:
        entry = self._entry(request.model)
        if entry is None or entry.upstream is None:
            raise ProviderConfigError("registry provider has no upstream configuration", provider=self.provider_name)
        api_key = self._api_key(entry)
        base_url = self._base_url(entry)
        if not api_key or not base_url:
            raise ProviderConfigError("registry provider is not configured", provider=self.provider_name)
        definition, binding = self._definition_and_binding(entry, request)
        if binding is None:
            raise ProviderFailure(
                "TokenHub async binding is missing",
                provider=self.provider_name,
                code="provider_protocol_error",
                status_code=502,
                retryable=False,
            )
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
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "provider task query failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                retryable=True,
            ) from exc

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        entry = self._entry(request.model)
        if entry is None or entry.upstream is None:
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
        if is_tokenhub_protocol and definition is not None and binding is not None:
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
                capability = (binding.capability if binding is not None else None) or {}
                is_async = is_tokenhub_protocol and bool(
                    binding is not None
                    and binding.task_query_suffix
                    and capability.get("sync") is False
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
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "provider request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                retryable=True,
            ) from exc


__all__ = ["TokenHubProviderAdapter"]
