from __future__ import annotations

"""Generic HTTP provider adapter for models configured only through the Heart registry.

RightHand supplies protocol-specific metadata in `options` (protocol/API suffix).
The adapter is deliberately conservative: it uses the registry upstream address and
credential, builds a small OpenAI-style payload for text chat, and a generic
model/prompt payload for media generations. Vendor-specific adapters remain
preferred whenever they exist.
"""

import os
import time
from typing import Any

import httpx

from app.domain.errors import ProviderConfigError, ProviderFailure
from app.domain.models.model_registry import ModelEntry, ModelRegistry
from app.domain.models.provider import ProviderRequest, ProviderResponse
from app.core.observability.tracing import outgoing_trace_headers
from app.infrastructure.providers.base import ProviderAdapter


class RegistryProviderAdapter(ProviderAdapter):
    """Registry-backed generic adapter registered for providers without a custom one."""

    capabilities = {"modalities": ["text", "image", "video", "audio"], "generic": True}

    def __init__(
        self,
        provider_name: str,
        registry: ModelRegistry,
        settings: Any = None,
        *,
        credential_resolver: Any = None,
    ) -> None:
        self.provider_name = provider_name
        self.registry = registry
        self.settings = settings
        self._entries = [entry for entry in registry.models if entry.provider == provider_name]
        self._credential_envs = {
            entry.upstream.api_key_env
            for entry in self._entries
            if entry.upstream is not None and entry.upstream.api_key_env
        }
        self._credential_resolver = credential_resolver
        self._configured_fallback = any(
            os.getenv(name) for name in self._credential_envs
        )
        self._health_fallback = "healthy" if self._configured_fallback else "unconfigured"

    def _environment_value(self, env_name: str) -> str | None:
        if self._credential_resolver is not None:
            try:
                value = self._credential_resolver(env_name)
            except Exception:
                value = None
            if value:
                return str(value)
        if self._credential_resolver is None:
            value = os.getenv(env_name)
            return value if value else None
        # An explicit DB reference is authoritative; if it is unresolvable or
        # removed the resolver itself falls back to the process environment.
        return None

    def _is_configured(self) -> bool:
        if self._credential_resolver is not None:
            names = {
                entry.upstream.api_key_env
                for entry in getattr(self.registry, "models", [])
                if entry.provider.casefold() == self.provider_name.casefold()
                and entry.upstream is not None
                and entry.upstream.api_key_env
            }
            names.update(self._credential_envs)
            return any(self._environment_value(name) for name in names)
        return self._configured_fallback

    @property
    def configured(self) -> bool:
        return self._is_configured()

    @configured.setter
    def configured(self, value: bool) -> None:
        self._configured_fallback = bool(value)

    @property
    def health(self) -> str:
        if self._credential_resolver is None:
            return self._health_fallback
        return "healthy" if self._is_configured() else "unconfigured"

    @health.setter
    def health(self, value: str) -> None:
        self._health_fallback = str(value or "healthy")

    def _entry(self, model: str) -> ModelEntry | None:
        finder = getattr(self.registry, "find_provider_model", None)
        if callable(finder):
            entry = finder(self.provider_name, model)
            if entry is not None:
                return entry
        for entry in self._entries:
            if entry.model_name == model:
                return entry
        return None

    def _require_entry(self, model: str) -> ModelEntry:
        entry = self._entry(model)
        if entry is None:
            raise ProviderFailure(
                f"unknown model '{model}' for provider '{self.provider_name}'",
                provider=self.provider_name,
                code="model_not_found",
                status_code=400,
                retryable=False,
                details={"provider": self.provider_name, "model": model},
            )
        return entry

    def _api_key(self, entry: ModelEntry) -> str | None:
        upstream = entry.upstream
        if upstream is None or not upstream.api_key_env:
            return None
        return self._environment_value(upstream.api_key_env)

    @staticmethod
    def _base_url(entry: ModelEntry) -> str | None:
        upstream = entry.upstream
        if upstream is None:
            return None
        if upstream.base_url:
            return upstream.base_url.rstrip("/")
        if upstream.base_url_env:
            value = os.getenv(upstream.base_url_env)
            if value:
                return value.strip().rstrip("/")
        return None

    @staticmethod
    def _payload(request: ProviderRequest, protocol: str) -> dict[str, Any]:
        proto = (protocol or "").casefold()
        params = dict(request.params or {})
        if "response" in proto:
            return {"model": request.model, "input": request.prompt}
        if "embedding" in proto:
            return {"model": request.model, "input": request.prompt}
        if "anthropic" in proto or "claude" in proto:
            return {
                "model": request.model,
                "messages": [{"role": "user", "content": request.prompt}],
                "max_tokens": params.get("max_tokens", 1024),
            }
        if "image" in proto:
            payload = {"model": request.model, "prompt": request.prompt, "n": params.get("n", 1)}
            for key in ("size", "aspect_ratio", "negative_prompt"):
                if params.get(key) is not None:
                    payload[key] = params[key]
            return payload
        if "audio" in proto or "tts" in proto:
            return {"model": request.model, "input": request.prompt, "text": request.prompt}
        if "video" in proto:
            payload = {"model": request.model, "prompt": request.prompt}
            for key in ("duration", "duration_ms", "aspect_ratio", "audio"):
                if params.get(key) is not None:
                    payload[key] = params[key]
            return payload
        return {"model": request.model, "messages": [{"role": "user", "content": request.prompt}]}

    @staticmethod
    def _extract_content(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0] or {}
            message = first.get("message") or {}
            if isinstance(message, dict) and message.get("content"):
                return str(message["content"])
            if first.get("text"):
                return str(first["text"])
        for key in ("content", "text", "output_text", "prompt", "video_url", "url", "data"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return ""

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
        url = base_url + suffix
        body = self._payload(request, protocol)
        upstream = entry.upstream
        headers = {"Content-Type": "application/json"}
        if upstream.auth_query_param:
            url = f"{url}?{upstream.auth_query_param}={api_key}"
        else:
            headers[upstream.auth_header or "Authorization"] = f"{upstream.auth_prefix or 'Bearer '}{api_key}"
        headers.update(upstream.extra_headers or {})
        headers.update(outgoing_trace_headers())
        started = time.perf_counter()
        try:
            with httpx.Client(timeout=upstream.timeout_seconds) as client:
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
            data = response.json()
            content = self._extract_content(data)
            if not content:
                raise ProviderFailure(
                    "provider response has no content",
                    provider=self.provider_name,
                    code="provider_protocol_error",
                    failure_mode="provider_protocol_error",
                    retryable=False,
                )
            return ProviderResponse(
                content=content,
                artifact_uri=str(data.get("url") or data.get("video_url") or f"provider://{self.provider_name}/{request.task_id}"),
                provider=self.provider_name,
                model_version=str(data.get("model") or request.model),
                metadata={
                    "provider_status": "ok",
                    "degraded": False,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                    "usage": data.get("usage") or {},
                },
            )
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "provider request timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "provider request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
            ) from exc
        except ValueError as exc:
            raise ProviderFailure("provider response is not JSON", provider=self.provider_name, code="provider_protocol_error", retryable=False) from exc


__all__ = ["RegistryProviderAdapter"]
