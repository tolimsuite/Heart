from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.infrastructure.providers.base import (
    ProviderConfigError,
    ProviderFailure,
    ProviderRequest,
    ProviderResponse,
)
from app.infrastructure.providers.doubao_adapter import DoubaoProviderAdapter
from app.infrastructure.providers.mock_provider import MockProvider
from app.infrastructure.providers.registry import ProviderRegistry
from app.infrastructure.providers.seedance_adapter import SeedanceProviderAdapter


def _request() -> ProviderRequest:
    return ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="mock",
        model="test-model",
        prompt="ENHANCED_PROMPT_ONLY",
        params={"temperature": 0.2},
        metadata={"harness_version": "v1"},
    )


def _fake_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_provider_request_forbids_raw_prompt():
    with pytest.raises(Exception):
        ProviderRequest(
            task_id="t",
            trace_id="tr",
            provider="mock",
            model="m",
            prompt="enhanced",
            raw_prompt="raw",
        )


def test_doubao_maps_enhanced_prompt_and_no_raw_prompt(monkeypatch):
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "doubao_request_1",
                "model": "test-model",
                "choices": [{"message": {"content": "provider result"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3},
            },
        )

    client = _fake_client(handler)
    adapter = DoubaoProviderAdapter(
        api_key=("test" + "-key"),
        base_url="https://fake.example/api/v3",
        client=client,
    )
    result = adapter.invoke(_request())
    client.close()

    assert result.provider == "doubao"
    assert result.content == "provider result"
    assert captured["json"]["messages"][0]["content"] == "ENHANCED_PROMPT_ONLY"
    assert "messages" in captured["json"]
    assert "raw_prompt" not in captured["json"]
    assert captured["headers"]["authorization"] == "Bearer test-key"


def test_doubao_missing_credentials_is_explicit_or_degraded(monkeypatch):
    adapter = DoubaoProviderAdapter(
        api_key=None,
        base_url="https://fake.example/api/v3",
        fallback_to_mock=False,
    )
    with pytest.raises(ProviderConfigError):
        adapter.invoke(_request())

    fallback = DoubaoProviderAdapter(
        api_key=None,
        base_url="https://fake.example/api/v3",
        fallback_to_mock=True,
        mock_provider=MockProvider(),
    )
    response = fallback.invoke(_request())
    assert response.provider == "mock"
    assert response.metadata["degraded"] is True
    assert response.metadata["degraded_reason"] == "missing_credentials"


def test_doubao_http_error_maps_to_failure_modes_and_retry_action():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "upstream unavailable"})

    client = _fake_client(handler)
    adapter = DoubaoProviderAdapter(
        api_key=("test" + "-key"),
        base_url="https://fake.example/api/v3",
        client=client,
    )
    with pytest.raises(ProviderFailure) as error:
        adapter.invoke(_request())
    client.close()
    assert error.value.failure_mode == "provider_http_error"
    assert error.value.retry_action == "retry_with_backoff"
    assert error.value.retryable is True


def test_seedance_submit_poll_and_callback(monkeypatch):
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "vid_job_1", "status": "queued"})
        return httpx.Response(
            200,
            json={
                "task_id": "vid_job_1",
                "status": "succeeded",
                "video_url": "https://fake.example/video.mp4",
                "model": "seedance-test",
            },
        )

    client = _fake_client(handler)
    adapter = SeedanceProviderAdapter(
        api_key=("test" + "-key"),
        base_url="https://fake.example",
        client=client,
        poll_interval_ms=0,
        max_poll_attempts=2,
    )
    submission = adapter.submit(_request())
    assert submission.provider_task_id == "vid_job_1"
    polled = adapter.poll(submission.provider_task_id)
    assert polled.status == "success"
    assert polled.response is not None
    assert polled.response.content.endswith("video.mp4")
    callback = adapter.handle_callback(
        {"task_id": "vid_job_1", "status": "succeeded", "data": {"url": "x"}}
    )
    assert callback["status"] == "succeeded"
    client.close()
    assert [method for method, _ in calls] == ["POST", "GET"]


def test_seedance_missing_credentials_is_explicit_or_degraded():
    adapter = SeedanceProviderAdapter(
        api_key=None,
        base_url=None,
        fallback_to_mock=False,
    )
    with pytest.raises(ProviderConfigError):
        adapter.submit(_request())

    fallback = SeedanceProviderAdapter(
        api_key=None,
        base_url=None,
        fallback_to_mock=True,
        mock_provider=MockProvider(),
        poll_interval_ms=0,
        max_poll_attempts=1,
    )
    response = fallback.invoke(_request())
    assert response.metadata["degraded"] is True


def test_provider_registry_descriptors_include_required_fields():
    registry = ProviderRegistry(
        [
            MockProvider(),
            DoubaoProviderAdapter(api_key=None, fallback_to_mock=False),
            SeedanceProviderAdapter(api_key=None, base_url=None),
        ]
    )
    for name in ("mock", "doubao", "seedance"):
        descriptor = registry.describe(name)
        assert {
            "capabilities",
            "health",
            "quota",
            "timeout_ms",
            "retry_policy",
            "configured",
        }.issubset(descriptor)
