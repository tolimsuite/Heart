from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config.settings import Settings
from app.domain.models.model_registry import (
    ModelEntry,
    ModelRegistry,
    UpstreamEndpointConfig,
)
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.base import ProviderConfigError, ProviderFailure
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter

ROOT = Path(__file__).resolve().parents[2]
IMAGE_MODEL = "hy-image-v3.5-preview"
ASYNC_MODEL = "minimax-video-h3-lite"


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        **overrides,
    )


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    return load_model_registry(_settings(tmp_path))


def _entry(registry: ModelRegistry, name: str) -> ModelEntry:
    return next(entry for entry in registry.models if entry.model_name == name)


def _default_codes(entry: ModelEntry):
    definition = next(
        item
        for item in entry.capability_definitions
        if item.enabled and item.default_capability
    )
    binding = next(
        item for item in definition.bindings if item.enabled and item.default_binding
    )
    return definition, binding


def _request(
    entry: ModelEntry,
    *,
    capability_code: str | None = None,
    binding_code: str | None = None,
    model: str | None = None,
) -> ProviderRequest:
    definition, binding = _default_codes(entry)
    return ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="tencent",
        model=model or entry.model_name,
        prompt="a cat",
        params={"resolution": "720p", "duration_ms": 5000},
        metadata={
            "capability_code": (
                definition.code if capability_code is None else capability_code
            ),
            "binding_code": binding.code if binding_code is None else binding_code,
            "capability_parameters": {"prompt": "a cat"},
            "orchestration_options": {
                "right_hand_protocol": binding.protocol,
                "right_hand_api_suffix": binding.api_suffix,
            },
        },
    )


def test_unknown_capability_code_fails_before_vendor_post(registry):
    entry = _entry(registry, IMAGE_MODEL)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry, capability_code="ghost_capability"))

    error = raised.value
    assert error.code == "capability_not_found"
    assert error.status_code == 400
    assert error.retryable is False
    assert "ghost_capability" in error.message
    assert entry.model_name in error.message
    assert calls == []


def test_unknown_binding_code_fails_before_vendor_post(registry):
    entry = _entry(registry, IMAGE_MODEL)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry, binding_code="ghost_binding"))

    error = raised.value
    assert error.code == "binding_not_found"
    assert error.status_code == 400
    assert error.retryable is False
    assert error.details["binding_code"] == "ghost_binding"
    assert calls == []


def test_unknown_model_fails_for_invoke_and_query_task(registry):
    entry = _entry(registry, IMAGE_MODEL)
    request = _request(entry, model="ghost-model")
    calls: list[httpx.Request] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        calls.append(http_request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as invoked:
            adapter.invoke(request)
        with pytest.raises(ProviderFailure) as queried:
            adapter.query_task(request, "task_unknown")

    for raised in (invoked, queried):
        error = raised.value
        assert error.code == "model_not_found"
        assert error.status_code == 400
        assert error.retryable is False
        assert error.details == {"provider": "tencent", "model": "ghost-model"}
        assert error.message == "unknown model 'ghost-model' for provider 'tencent'"
    assert calls == []


def test_registry_adapter_unknown_model_is_not_replaced_by_first_entry(registry):
    entry = _entry(registry, IMAGE_MODEL)
    request = _request(entry, model="ghost-model")
    adapter = RegistryProviderAdapter("tencent", registry)

    with pytest.raises(ProviderFailure) as raised:
        adapter.invoke(request)

    error = raised.value
    assert error.code == "model_not_found"
    assert error.status_code == 400
    assert error.retryable is False
    assert error.details == {"provider": "tencent", "model": "ghost-model"}


def test_existing_entry_without_upstream_keeps_provider_config_error():
    registry = ModelRegistry(
        models=[ModelEntry(provider="tencent", model_name="unconfigured-model")]
    )
    request = ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="tencent",
        model="unconfigured-model",
        prompt="a cat",
    )
    adapter = RegistryProviderAdapter("tencent", registry)

    with pytest.raises(ProviderConfigError) as raised:
        adapter.invoke(request)

    assert raised.value.code == "provider_config_error"
    assert raised.value.status_code == 503


def test_missing_codes_use_default_capability_and_binding(registry):
    entry = _entry(registry, IMAGE_MODEL)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        response = adapter.invoke(_request(entry, capability_code="", binding_code=""))

    assert response.content == "https://example.test/a.png"
    assert len(calls) == 1
    assert calls[0].method == "POST"


def test_model_without_definitions_fails_explicitly(registry):
    bare_registry = ModelRegistry(
        models=[
            ModelEntry(
                provider="tencent",
                model_name="bare-model",
                upstream=UpstreamEndpointConfig(
                    base_url="https://example.test/v1",
                    api_key_env="TENCENT_API_KEY",
                ),
            )
        ]
    )
    request = ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="tencent",
        model="bare-model",
        prompt="a cat",
    )
    calls: list[httpx.Request] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        calls.append(http_request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", bare_registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(request)

    assert raised.value.code == "capability_not_found"
    assert raised.value.status_code == 400
    assert raised.value.retryable is False
    assert calls == []


def test_model_without_enabled_bindings_fails_explicitly(registry):
    entry = _entry(registry, IMAGE_MODEL)
    request = _request(entry, binding_code="")
    entry.capability_definitions[0].bindings = []
    calls: list[httpx.Request] = []

    def handler(http_request: httpx.Request) -> httpx.Response:
        calls.append(http_request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/a.png"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(request)

    assert raised.value.code == "binding_not_found"
    assert raised.value.status_code == 400
    assert raised.value.retryable is False
    assert calls == []


def test_polling_retries_transient_500_without_resubmitting(registry):
    entry = _entry(registry, ASYNC_MODEL)
    submits = 0
    polls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits, polls
        if request.method == "POST":
            submits += 1
            return httpx.Response(200, json={"task_id": "task_retry"})
        polls += 1
        if polls == 1:
            return httpx.Response(500, json={"error": "transient"})
        if polls == 2:
            return httpx.Response(
                200, json={"task_id": "task_retry", "status": "processing"}
            )
        return httpx.Response(
            200,
            json={
                "task_id": "task_retry",
                "status": "succeeded",
                "video_url": "https://example.test/video.mp4",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        response = adapter.invoke(_request(entry))

    assert submits == 1
    assert polls >= 3
    assert response.content == "https://example.test/video.mp4"
    assert response.metadata["poll_attempts"] >= 3


def test_polling_terminal_failure_does_not_resubmit(registry):
    entry = _entry(registry, ASYNC_MODEL)
    submits = 0
    polls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits, polls
        if request.method == "POST":
            submits += 1
            return httpx.Response(200, json={"task_id": "task_failed"})
        polls += 1
        return httpx.Response(
            200, json={"task_id": "task_failed", "status": "failed"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry))

    error = raised.value
    assert submits == 1
    assert polls == 1
    assert error.code == "provider_job_failed"
    assert error.retryable is False
    assert error.details["submitted"] is True
    assert error.details["task_id"] == "task_failed"


def test_polling_auth_error_is_not_retried(registry):
    entry = _entry(registry, ASYNC_MODEL)
    submits = 0
    polls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits, polls
        if request.method == "POST":
            submits += 1
            return httpx.Response(200, json={"task_id": "task_auth"})
        polls += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry))

    error = raised.value
    assert submits == 1
    assert polls == 1
    assert error.code == "provider_auth_error"
    assert error.retryable is False
    assert error.details["http_status"] == 401
    assert error.details["submitted"] is True


def test_polling_deadline_returns_provider_timeout_with_submitted_details(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    settings = _settings(tmp_path, tokenhub_poll_timeout_ms=1)
    registry = load_model_registry(settings)
    entry = _entry(registry, ASYNC_MODEL)
    submits = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal submits
        if request.method == "POST":
            submits += 1
            return httpx.Response(200, json={"task_id": "task_timeout"})
        return httpx.Response(
            200, json={"task_id": "task_timeout", "status": "processing"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, settings, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry))

    error = raised.value
    assert submits == 1
    assert error.code == "provider_timeout"
    assert error.status_code == 504
    assert error.failure_mode == "provider_timeout"
    assert error.to_dict()["failure_modes"] == ["provider_timeout"]
    assert error.details["submitted"] is True
    assert error.details["task_id"] == "task_timeout"
    assert error.details["attempts"] >= 1
    assert "status" in error.details


@pytest.mark.parametrize(
    ("transport_error", "expected_code", "expected_status", "expected_failure_mode"),
    [
        (httpx.ReadTimeout("timed out"), "provider_timeout", 504, "provider_timeout"),
        (
            httpx.ConnectError("connection failed"),
            "provider_unavailable",
            502,
            "provider_unavailable",
        ),
    ],
)
def test_tokenhub_invoke_transport_failures_set_code_and_failure_mode(
    registry,
    transport_error,
    expected_code,
    expected_status,
    expected_failure_mode,
):
    entry = _entry(registry, IMAGE_MODEL)

    def handler(request: httpx.Request) -> httpx.Response:
        raise transport_error

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.invoke(_request(entry))

    error = raised.value
    assert error.code == expected_code
    assert error.status_code == expected_status
    assert error.failure_mode == expected_failure_mode
    assert error.to_dict()["failure_modes"] == [expected_failure_mode]


@pytest.mark.parametrize(
    ("transport_error", "expected_code", "expected_status", "expected_failure_mode"),
    [
        (httpx.ReadTimeout("timed out"), "provider_timeout", 504, "provider_timeout"),
        (
            httpx.ConnectError("connection failed"),
            "provider_unavailable",
            502,
            "provider_unavailable",
        ),
    ],
)
def test_tokenhub_query_task_transport_failures_set_code_and_failure_mode(
    registry,
    transport_error,
    expected_code,
    expected_status,
    expected_failure_mode,
):
    entry = _entry(registry, ASYNC_MODEL)

    def handler(request: httpx.Request) -> httpx.Response:
        raise transport_error

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = TokenHubProviderAdapter(
            "tencent", registry, client=client, sleep=lambda _: None
        )
        with pytest.raises(ProviderFailure) as raised:
            adapter.query_task(_request(entry), "task_query_failure")

    error = raised.value
    assert error.code == expected_code
    assert error.status_code == expected_status
    assert error.failure_mode == expected_failure_mode
    assert error.to_dict()["failure_modes"] == [expected_failure_mode]
    assert error.details == {"task_id": "task_query_failure", "submitted": True}


@pytest.mark.parametrize(
    ("transport_error", "expected_code", "expected_status", "expected_failure_mode"),
    [
        (httpx.ReadTimeout("timed out"), "provider_timeout", 504, "provider_timeout"),
        (
            httpx.ConnectError("connection failed"),
            "provider_unavailable",
            502,
            "provider_unavailable",
        ),
    ],
)
def test_registry_adapter_transport_failures_set_code_and_failure_mode(
    monkeypatch,
    transport_error,
    expected_code,
    expected_status,
    expected_failure_mode,
):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret-key")

    class _RaisingClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            raise transport_error

    monkeypatch.setattr("httpx.Client", _RaisingClient)
    registry = ModelRegistry(
        models=[
            ModelEntry(
                provider="deepseek",
                model_name="deepseek-flash",
                upstream=UpstreamEndpointConfig(
                    base_url="https://provider.example/v1",
                    api_key_env="TEST_PROVIDER_KEY",
                ),
            )
        ]
    )
    adapter = RegistryProviderAdapter("deepseek", registry)
    with pytest.raises(ProviderFailure) as raised:
        adapter.invoke(
            ProviderRequest(
                task_id="task_registry_failure",
                trace_id="trace_registry_failure",
                provider="deepseek",
                model="deepseek-flash",
                prompt="hello",
                metadata={
                    "orchestration_options": {
                        "right_hand_protocol": "openai-chat",
                        "right_hand_api_suffix": "/chat/completions",
                    }
                },
            )
        )

    error = raised.value
    assert error.code == expected_code
    assert error.status_code == expected_status
    assert error.failure_mode == expected_failure_mode
    assert error.to_dict()["failure_modes"] == [expected_failure_mode]
