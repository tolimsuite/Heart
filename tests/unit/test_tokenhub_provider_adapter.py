from __future__ import annotations

import json
from pathlib import Path

import httpx

from app.core.config.settings import Settings
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.model_registry import load_model_registry
from app.infrastructure.providers.tokenhub_adapter import TokenHubProviderAdapter

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )


def _entry(registry, name):
    return next(entry for entry in registry.models if entry.model_name == name)


def _request(entry, prompt, *, capability_parameters=None, params=None):
    definition = entry.capability_definitions[0]
    binding = definition.bindings[0]
    return ProviderRequest(
        task_id="task_test",
        trace_id="trace_test",
        provider="tencent",
        model=entry.model_name,
        prompt=prompt,
        params=params or {},
        metadata={
            "capability_code": definition.code,
            "binding_code": binding.code,
            "capability_parameters": capability_parameters or {},
            "orchestration_options": {
                "right_hand_protocol": binding.protocol,
                "right_hand_api_suffix": binding.api_suffix,
            },
        },
    )


def test_tokenhub_adapter_builds_image_payload_from_capability_definition(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    registry = load_model_registry(_settings(tmp_path))
    entry = _entry(registry, "hy-image-v3.5-preview")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"url": "https://example.test/image.png"}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
    definition = entry.capability_definitions[0]
    response = adapter.invoke(
        _request(entry, "draw a cat", capability_parameters={"size": "1024x1024", "seed": 7})
    )
    client.close()

    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert calls[0].url.path == "/v1/wand/hunyuan-image/v35-generation"
    body = json.loads(calls[0].content)
    assert body["model"] == "hy-image-v3.5-preview"
    assert body["messages"][0]["content"][0]["text"] == "draw a cat"
    assert body["size"] == "1024x1024"
    assert body["seed"] == 7
    assert definition.code == "wand_hunyuan_image_v35_generation"
    assert response.content == "https://example.test/image.png"
    assert response.artifact_uri == "https://example.test/image.png"


def test_tokenhub_adapter_async_video_builds_content_and_polls_task(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    registry = load_model_registry(_settings(tmp_path))
    entry = _entry(registry, "minimax-video-h3-lite")
    requests = []
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "task_runtime_1"})
        polls["count"] += 1
        if polls["count"] == 1:
            return httpx.Response(200, json={"task_id": "task_runtime_1", "status": "processing"})
        return httpx.Response(200, json={
            "task_id": "task_runtime_1",
            "status": "succeeded",
            "video_url": "https://example.test/video.mp4",
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
    response = adapter.invoke(
        _request(
            entry,
            "A cat walking through rain",
            capability_parameters={"resolution": "768P", "duration": 5},
            params={"duration_ms": 5000, "aspect_ratio": "16:9"},
        )
    )
    client.close()

    assert len(requests) == 3
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/v1/wand/minimax-video-v2/generation"
    submit = json.loads(requests[0].content)
    assert submit["model"] == "minimax-video-h3-lite"
    assert submit["content"][0]["text"] == "A cat walking through rain"
    assert submit["duration"] == 5
    assert submit["resolution"] == "768P"
    assert submit["ratio"] == "16:9"
    assert requests[1].method == "GET"
    assert requests[1].url.path == "/v1/wand/minimax-video-v2/tasks/task_runtime_1"
    assert response.content == "https://example.test/video.mp4"
    assert response.metadata["provider_task_id"] == "task_runtime_1"
    assert response.metadata["poll_attempts"] == 2


def test_tokenhub_deferred_submit_returns_pending_and_query_task_resolves(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    registry = load_model_registry(_settings(tmp_path))
    entry = _entry(registry, "minimax-video-h3-lite")
    requests = []
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "task_runtime_deferred"})
        polls["count"] += 1
        if polls["count"] == 1:
            return httpx.Response(200, json={"task_id": "task_runtime_deferred", "status": "processing"})
        return httpx.Response(200, json={
            "task_id": "task_runtime_deferred",
            "status": "succeeded",
            "video_url": "https://example.test/video.mp4",
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
    request = _request(
        entry,
        "A cat walking through rain",
        capability_parameters={"resolution": "768P", "duration": 5},
        params={"duration_ms": 5000, "aspect_ratio": "16:9"},
    )
    request.metadata["defer_polling"] = True
    pending = adapter.invoke(request)
    assert pending.metadata["pending"] is True
    assert pending.metadata["provider_task_id"] == "task_runtime_deferred"
    assert pending.content == ""
    assert pending.artifact_uri == ""
    assert len(requests) == 1
    assert requests[0].method == "POST"

    assert adapter.query_task(request, "task_runtime_deferred") is None
    resolved = adapter.query_task(request, "task_runtime_deferred")
    client.close()
    assert resolved is not None
    assert resolved.artifact_uri == "https://example.test/video.mp4"
    assert resolved.metadata["provider_task_id"] == "task_runtime_deferred"
    assert len(requests) == 3
    assert requests[1].method == "GET"
    assert requests[1].url.path == "/v1/wand/minimax-video-v2/tasks/task_runtime_deferred"


def test_tokenhub_adapter_async_3d_uses_post_task_query(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    registry = load_model_registry(_settings(tmp_path))
    entry = _entry(registry, "hy-3d-3.0")
    requests = []
    polls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/api/3d/submit":
            return httpx.Response(200, json={"task_id": "task_3d_1"})
        polls["count"] += 1
        if polls["count"] == 1:
            return httpx.Response(200, json={"id": "task_3d_1", "status": "processing"})
        return httpx.Response(200, json={
            "id": "task_3d_1",
            "status": "succeeded",
            "result": {"model_url": "https://example.test/model.glb"},
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
    response = adapter.invoke(
        _request(entry, "a low poly teapot", capability_parameters={"prompt": "a low poly teapot"})
    )
    client.close()

    assert len(requests) == 3
    assert all(request.method == "POST" for request in requests)
    assert requests[1].url.path == "/v1/api/3d/query"
    query = json.loads(requests[1].content)
    assert query == {"model": "hy-3d-3.0", "id": "task_3d_1"}
    assert response.content == "https://example.test/model.glb"


def test_all_async_tokenhub_bindings_have_query_suffix(tmp_path):
    registry = load_model_registry(_settings(tmp_path))
    async_bindings = [
        (entry.route_key, definition.code, binding)
        for entry in registry.models
        for definition in entry.capability_definitions
        for binding in definition.bindings
        if isinstance(binding.capability, dict) and binding.capability.get("sync") is False
    ]
    assert async_bindings
    assert all(binding.task_query_suffix for _, _, binding in async_bindings)



def test_generation_task_request_carries_capability_parameters():
    from app.core.contracts import GenerationTaskRequest

    request = GenerationTaskRequest(
        raw_prompt="a cat",
        capability_code="video_generation",
        binding_code="default",
        parameters={"resolution": "768P", "duration": 5},
    )
    assert request.parameters == {"resolution": "768P", "duration": 5}
    assert request.capability_code == "video_generation"
    assert request.binding_code == "default"

def test_tokenhub_async_poll_parses_list_wrapped_kling_status_and_outputs(tmp_path, monkeypatch):
    monkeypatch.setenv("TENCENT_API_KEY", "test-key")
    registry = load_model_registry(_settings(tmp_path))
    entry = _entry(registry, "kling-video-v4")
    requests = []
    polls = {"count": 0}
    task_id = "1470912044-kling_video_v4-44ca39cf44fd48a6be8ce4eb6e9d585b"
    final_url = "https://example.test/kling.mp4"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": task_id})
        polls["count"] += 1
        if polls["count"] == 1:
            return httpx.Response(200, json={"code": 0, "message": "SUCCEED", "data": [{"status": "running"}]})
        return httpx.Response(200, json={
            "code": 0,
            "message": "SUCCEED",
            "data": [{"status": "succeeded", "outputs": [{"type": "video", "duration": "5.041", "url": final_url}]}],
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = TokenHubProviderAdapter("tencent", registry, client=client, sleep=lambda _: None)
    response = adapter.invoke(
        _request(
            entry,
            "A small blue circle on a plain white background.",
            capability_parameters={"prompt": "A small blue circle on a plain white background."},
        )
    )
    client.close()
    assert len(requests) == 3
    assert requests[1].method == "GET"
    assert requests[1].url.path == "/v1/wand/kling/tasks/" + task_id
    assert response.content == final_url
    assert response.artifact_uri == final_url
    assert response.metadata["provider_task_id"] == task_id
    assert response.metadata["poll_attempts"] == 2
    assert response.metadata["remote_status"] == "succeeded"
