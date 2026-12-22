from __future__ import annotations

import time
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from app.core.config.settings import Settings
from app.infrastructure.providers.base import (
    ProviderAdapter,
    ProviderConfigError,
    ProviderFailure,
    ProviderRequest,
    ProviderResponse,
)
from app.infrastructure.providers.mock_provider import MockProvider


class ProviderTaskSubmission(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider_task_id: str
    status: str = "queued"
    raw: dict[str, Any] = {}


class ProviderPollResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider_task_id: str
    status: str
    response: ProviderResponse | None = None
    error: dict[str, Any] | None = None
    raw: dict[str, Any] = {}


class SeedanceProviderAdapter(ProviderAdapter):
    """Seedance asynchronous video adapter with submit/poll/callback methods."""

    provider_name = "seedance"
    capabilities = {
        "modalities": ["video"],
        "async": True,
        "polling": True,
        "callbacks": True,
    }
    quota = {"concurrent_jobs": 5}
    timeout_ms = 60_000
    retry_policy = {"max_attempts": 3, "backoff_ms": 1_000}

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        fallback_to_mock: bool | None = None,
        mock_provider: MockProvider | None = None,
        client: httpx.Client | None = None,
        submit_path: str = "/v1/videos/generations",
        poll_path: str = "/v1/videos/generations/{task_id}",
        poll_interval_ms: int = 500,
        max_poll_attempts: int = 60,
    ) -> None:
        self.api_key = api_key or (settings.seedance_api_key if settings else None)
        self.base_url = (
            base_url or (settings.seedance_base_url if settings else None) or ""
        ).rstrip("/")
        self.fallback_to_mock = (
            settings.provider_fallback_to_mock
            if fallback_to_mock is None and settings is not None
            else bool(fallback_to_mock)
        )
        self.timeout_ms = settings.provider_timeout_ms if settings else self.timeout_ms
        self.submit_path = submit_path
        self.poll_path = poll_path
        self.poll_interval_ms = max(0, poll_interval_ms)
        self.max_poll_attempts = max(1, max_poll_attempts)
        self.mock_provider = mock_provider or MockProvider()
        self._client = client
        self.configured = bool(self.api_key and self.base_url)
        self.health = "healthy" if self.configured else "unconfigured"

    def _http_client(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        return httpx.Client(timeout=self.timeout_ms / 1000.0)

    def _headers(self) -> dict[str, str]:
        from app.core.observability.tracing import outgoing_trace_headers

        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **outgoing_trace_headers(),
        }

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

    def submit(self, request: ProviderRequest) -> ProviderTaskSubmission:
        if not self.configured:
            if self.fallback_to_mock:
                mock = self._degraded_response(request)
                return ProviderTaskSubmission(
                    provider_task_id=f"mock-{request.task_id}",
                    status="succeeded",
                    raw={"degraded_response": mock.model_dump()},
                )
            raise ProviderConfigError(
                "SEEDANCE_API_KEY or SEEDANCE_BASE_URL is not configured",
                provider=self.provider_name,
                details={
                    "required_env": ["SEEDANCE_API_KEY", "SEEDANCE_BASE_URL"]
                },
            )
        payload = {
            "model": request.model,
            "prompt": request.prompt,
            "params": request.params,
        }
        try:
            client = self._http_client()
            try:
                response = client.post(
                    f"{self.base_url}{self.submit_path}",
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout_ms / 1000.0,
                )
            finally:
                if self._client is None:
                    client.close()
            data = response.json()
            if response.status_code >= 400:
                raise ProviderFailure(
                    f"Seedance submit HTTP status {response.status_code}",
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
            task_id = (
                data.get("id")
                or data.get("task_id")
                or data.get("data", {}).get("id")
                or data.get("data", {}).get("task_id")
            )
            if not task_id:
                raise ProviderFailure(
                    "Seedance submit response has no task id",
                    provider=self.provider_name,
                    code="provider_protocol_error",
                    failure_mode="provider_protocol_error",
                    retry_action="manual_review",
                    retryable=False,
                )
            return ProviderTaskSubmission(
                provider_task_id=str(task_id),
                status=str(data.get("status") or "queued"),
                raw=data,
            )
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "Seedance submit timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc

        except httpx.RequestError as exc:
            raise ProviderFailure(
                "Seedance submit request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc

    def submit_task(self, request: ProviderRequest) -> ProviderTaskSubmission:
        """Alias used by queue/worker integrations."""

        return self.submit(request)

    def poll(self, provider_task_id: str) -> ProviderPollResult:
        if not self.configured:
            raise ProviderConfigError(
                "SEEDANCE_API_KEY or SEEDANCE_BASE_URL is not configured",
                provider=self.provider_name,
            )
        try:
            client = self._http_client()
            try:
                response = client.get(
                    f"{self.base_url}{self.poll_path.format(task_id=provider_task_id)}",
                    headers=self._headers(),
                    timeout=self.timeout_ms / 1000.0,
                )
            finally:
                if self._client is None:
                    client.close()
            data = response.json()
            if response.status_code >= 400:
                raise ProviderFailure(
                    f"Seedance poll HTTP status {response.status_code}",
                    provider=self.provider_name,
                    code="provider_http_error",
                    status_code=502,
                    failure_mode="provider_http_error",
                    retry_action="retry_with_backoff",
                    retryable=response.status_code >= 500,
                    details={"upstream_status": response.status_code},
                )
            status = str(
                data.get("status")
                or data.get("data", {}).get("status")
                or "unknown"
            ).casefold()
            if status in {"succeeded", "success", "completed", "done"}:
                content = (
                    data.get("video_url")
                    or data.get("url")
                    or data.get("data", {}).get("video_url")
                    or data.get("data", {}).get("url")
                    or ""
                )
                return ProviderPollResult(
                    provider_task_id=provider_task_id,
                    status="success",
                    response=ProviderResponse(
                        content=str(content),
                        artifact_uri=str(content) or f"provider://seedance/{provider_task_id}",
                        provider=self.provider_name,
                        model_version=str(data.get("model") or "seedance"),
                        metadata={
                            "provider_status": "ok",
                            "provider_task_id": provider_task_id,
                            "remote_status": status,
                            "usage": data.get("usage") or {},
                        },
                    ),
                    raw=data,
                )
            if status in {"failed", "error", "canceled", "cancelled"}:
                error = {
                    "code": "provider_job_failed",
                    "message": str(data.get("error") or data.get("message") or status),
                    "failure_modes": ["provider_job_failed"],
                    "retry_action": "retry_with_backoff",
                }
                return ProviderPollResult(
                    provider_task_id=provider_task_id,
                    status="failed",
                    error=error,
                    raw=data,
                )
            return ProviderPollResult(
                provider_task_id=provider_task_id,
                status=status if status in {"queued", "processing", "polling"} else "processing",
                raw=data,
            )
        except ProviderFailure:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderFailure(
                "Seedance poll timed out",
                provider=self.provider_name,
                code="provider_timeout",
                status_code=504,
                failure_mode="provider_timeout",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc

        except httpx.RequestError as exc:
            raise ProviderFailure(
                "Seedance poll request failed",
                provider=self.provider_name,
                code="provider_unavailable",
                status_code=502,
                failure_mode="provider_unavailable",
                retry_action="retry_with_backoff",
                retryable=True,
            ) from exc

    def query_task(self, provider_task_id: str) -> ProviderPollResult:
        """Alias used by polling workers."""

        return self.poll(provider_task_id)

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        if not self.configured:
            if self.fallback_to_mock:
                return self._degraded_response(request)
            raise ProviderConfigError(
                "SEEDANCE_API_KEY or SEEDANCE_BASE_URL is not configured",
                provider=self.provider_name,
            )
        submission = self.submit(request)
        if submission.status == "succeeded" and submission.raw.get("degraded_response"):
            return ProviderResponse.model_validate(submission.raw["degraded_response"])
        for _ in range(self.max_poll_attempts):
            polled = self.poll(submission.provider_task_id)
            if polled.response is not None:
                return polled.response
            if polled.status == "failed":
                details = polled.error or {}
                raise ProviderFailure(
                    str(details.get("message") or "Seedance job failed"),
                    provider=self.provider_name,
                    code="provider_job_failed",
                    status_code=502,
                    failure_mode="provider_job_failed",
                    retry_action=str(details.get("retry_action") or "retry_with_backoff"),
                    retryable=True,
                    details=details,
                )
            if self.poll_interval_ms:
                time.sleep(self.poll_interval_ms / 1000.0)
        raise ProviderFailure(
            "Seedance job polling timed out",
            provider=self.provider_name,
            code="provider_timeout",
            status_code=504,
            failure_mode="provider_timeout",
            retry_action="retry_with_backoff",
            retryable=True,
        )

    def handle_callback(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Normalize a provider callback; replay protection lives in CallbackService."""

        return {
            "provider": self.provider_name,
            "provider_task_id": payload.get("task_id")
            or payload.get("id")
            or payload.get("data", {}).get("task_id"),
            "status": str(payload.get("status") or "received").casefold(),
            "raw": payload,
        }

    def callback(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Alias used by callback intake services."""

        return self.handle_callback(payload)
