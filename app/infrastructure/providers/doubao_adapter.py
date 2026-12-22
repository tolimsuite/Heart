from __future__ import annotations

import time
from typing import Any

import httpx

from app.core.config.settings import Settings
from app.infrastructure.providers.base import (
    ProviderAdapter,
    ProviderConfigError,
    ProviderFailure,
    ProviderRequest,
    ProviderResponse,
)
from app.infrastructure.providers.mock_provider import MockProvider


class DoubaoProviderAdapter(ProviderAdapter):
    """OpenAI-compatible synchronous LLM adapter.

    The API key and base URL are read from environment-backed Settings. They
    are never persisted or written to audit details.
    """

    provider_name = "doubao"
    capabilities = {
        "modalities": ["text"],
        "streaming": False,
        "openai_compatible": True,
    }
    quota = {"requests_per_minute": 60}
    timeout_ms = 30_000
    retry_policy = {"max_attempts": 2, "backoff_ms": 500}

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        fallback_to_mock: bool | None = None,
        mock_provider: MockProvider | None = None,
        client: httpx.Client | None = None,
        chat_path: str = "/chat/completions",
    ) -> None:
        self.api_key = api_key or (settings.doubao_api_key if settings else None)
        self.base_url = (
            base_url
            or (settings.doubao_base_url if settings else None)
            or "https://ark.cn-beijing.volces.com/api/v3"
        ).rstrip("/")
        self.chat_path = chat_path if chat_path.startswith("/") else f"/{chat_path}"
        self.fallback_to_mock = (
            settings.provider_fallback_to_mock
            if fallback_to_mock is None and settings is not None
            else bool(fallback_to_mock)
        )
        self.timeout_ms = settings.provider_timeout_ms if settings else self.timeout_ms
        self.mock_provider = mock_provider or MockProvider()
        self._client = client
        self.configured = bool(self.api_key)
        self.health = "healthy" if self.configured else "unconfigured"

    def _http_client(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self.timeout_ms / 1000.0)

    def _degraded_response(self, request: ProviderRequest) -> ProviderResponse:
        response = self.mock_provider.invoke(request)
        metadata = dict(response.metadata)
        metadata.update(
            {
                "degraded": True,
                "degraded_reason": "missing_credentials",
                "configured_provider": self.provider_name,
                "provider_status": "degraded",
                "quality_metrics": {
                    **dict(metadata.get("quality_metrics") or {}),
                    "provider_degraded": 0.0,
                },
            }
        )
        return ProviderResponse(
            content=response.content,
            artifact_uri=response.artifact_uri,
            provider="mock",
            model_version=response.model_version,
            metadata=metadata,
        )

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        if not self.configured:
            if self.fallback_to_mock:
                return self._degraded_response(request)
            raise ProviderConfigError(
                "DOUBAO_API_KEY is not configured",
                provider=self.provider_name,
                details={"required_env": ["DOUBAO_API_KEY", "DOUBAO_BASE_URL"]},
            )

        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": "user", "content": request.prompt}],
            "stream": False,
        }
        for key in ("temperature", "top_p", "max_tokens"):
            if key in request.params:
                payload[key] = request.params[key]
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        from app.core.observability.tracing import outgoing_trace_headers

        headers.update(outgoing_trace_headers())
        try:
            client = self._http_client()
            try:
                response = client.post(
                    f"{self.base_url}{self.chat_path}",
                    headers=headers,
                    json=payload,
                    timeout=self.timeout_ms / 1000.0,
                )
            finally:
                if self._client is None:
                    client.close()
            if response.status_code >= 400:
                raise ProviderFailure(
                    f"Doubao HTTP status {response.status_code}",
                    provider=self.provider_name,
                    code="provider_http_error",
                    status_code=502,
                    failure_mode="provider_http_error",
                    retry_action="retry_with_backoff"
                    if response.status_code >= 500
                    else "manual_review",
                    retryable=response.status_code >= 500,
                    details={"upstream_status": response.status_code},
                )
            data = response.json()
            content = (
                data.get("choices", [{}])[0]
                .get("message", {})
                .get("content")
                or data.get("content")
                or ""
            )
            if not content:
                raise ProviderFailure(
                    "Doubao response has no content",
                    provider=self.provider_name,
                    code="provider_protocol_error",
                    failure_mode="provider_protocol_error",
                    retry_action="manual_review",
                    retryable=False,
                )
            metadata = {
                "provider_status": "ok",
                "degraded": False,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "usage": data.get("usage") or {},
                "request_id": data.get("id"),
                "model": data.get("model") or request.model,
            }
            return ProviderResponse(
                content=str(content),
                artifact_uri=f"provider://doubao/{request.task_id}",
                provider=self.provider_name,
                model_version=str(data.get("model") or request.model),
                metadata=metadata,
            )
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "Doubao request timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderFailure(
                "Doubao request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc
