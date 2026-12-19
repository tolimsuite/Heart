from __future__ import annotations

from urllib.parse import urlparse

from app.domain.models.model_registry import ModelEntry, ModelRegistry, UpstreamEndpointConfig
from app.domain.models.provider import ProviderRequest
from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter


class _Response:
    status_code = 200

    def json(self):
        return {"choices": [{"message": {"content": "heart says hi"}}], "usage": {"total_tokens": 3}}


class _Client:
    calls: list[tuple[str, dict, dict]] = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, headers, json):
        self.__class__.calls.append((url, headers, json))
        return _Response()


def test_registry_adapter_uses_upstream_and_right_hand_protocol_metadata(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret-key")
    monkeypatch.setattr("httpx.Client", _Client)
    _Client.calls.clear()
    registry = ModelRegistry(
        models=[
            ModelEntry(
                provider="deepseek",
                model_name="deepseek-flash",
                route_key="deepseek:deepseek-flash",
                modality="text",
                task="chat",
                upstream=UpstreamEndpointConfig(
                    base_url="https://provider.example/v1",
                    api_key_env="TEST_PROVIDER_KEY",
                ),
            )
        ]
    )
    adapter = RegistryProviderAdapter("deepseek", registry)
    assert adapter.configured is True

    response = adapter.invoke(
        ProviderRequest(
            task_id="task_1",
            trace_id="trace_1",
            provider="deepseek",
            model="deepseek-flash",
            prompt="你好",
            metadata={"orchestration_options": {"right_hand_protocol": "openai-chat", "right_hand_api_suffix": "/chat/completions"}},
        )
    )

    assert response.content == "heart says hi"
    url, headers, body = _Client.calls[-1]
    assert urlparse(url).path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer secret-key"
    assert body["model"] == "deepseek-flash"
    assert body["messages"][0]["content"] == "你好"


def test_container_registers_generic_adapter_for_every_registry_provider(tmp_path: Path, monkeypatch):
    from app.core.main import create_app
    from app.core.config.settings import Settings
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    from app.infrastructure.providers.registry_adapter import RegistryProviderAdapter as RPA

    app = create_app(
        Settings(
            base_dir=root,
            data_dir=tmp_path / "data",
            db_path=tmp_path / "data" / "db.sqlite",
            object_dir=tmp_path / "data" / "objects",
            vector_path=tmp_path / "data" / "vectors.json",
            harness_dir=root / "configs/harness",
        )
    )
    provider = app.state.container.provider_registry.find("deepseek")
    assert isinstance(provider, RPA)
