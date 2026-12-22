from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
SERVICE_TOKEN = "heart-relay-service-token"
UPSTREAM_KEY_ENV = "HEART_RELAY_TEST_API_KEY"
MODALITY_ROUTES = (
    "right-hand.text.relay-test",
    "right-hand.image.relay-test",
    "right-hand.audio.relay-test",
    "right-hand.video.relay-test",
)


class _UpstreamServer:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # noqa: D401
                return

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                owner.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                if self.path.startswith("/provider/v1/stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b"data: one\n\n")
                    self.wfile.flush()
                    self.wfile.write(b"data: two\n\n")
                    self.wfile.flush()
                    return
                payload = json.dumps(
                    {"echo": self.path, "method": self.command, "body": body.decode("utf-8")}
                ).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Upstream-Echo", "yes")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle
            do_PUT = _handle
            do_PATCH = _handle
            do_DELETE = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _registry_file(tmp_path: Path, base_url: str) -> Path:
    models = [
        {
            "provider": "relay-test",
            "model_name": f"relay-model-{index}",
            "route_key": route_key,
            "status": "active",
            "priority": 10,
            "upstream": {
                "base_url": f"{base_url}/provider/v1",
                "api_key_env": UPSTREAM_KEY_ENV,
                "extra_headers": {"X-Upstream-Route": "relay-test"},
            },
        }
        for index, route_key in enumerate(MODALITY_ROUTES)
    ]
    models.append(
        {
            "provider": "relay-test",
            "model_name": "deepseek-flash",
            "route_key": "tencent:deepseek/deepseek-flash",
            "status": "active",
            "priority": 10,
            "upstream": {
                "base_url": f"{base_url}/provider/v1",
                "api_key_env": UPSTREAM_KEY_ENV,
                "extra_headers": {"X-Upstream-Route": "slash-route-test"},
            },
        }
    )
    models.append(
        {
            "provider": "relay-test",
            "model_name": "relay-model-without-upstream",
            "route_key": "right-hand.text.no-upstream",
            "status": "active",
            "priority": 10,
        }
    )
    models.append(
        {
            "provider": "relay-test",
            "model_name": "relay-model-from-env",
            "route_key": "right-hand.text.relay-env",
            "status": "active",
            "priority": 10,
            "upstream": {
                "base_url_env": "HEART_RELAY_TEST_UPSTREAM_BASE_URL",
                "api_key_env": UPSTREAM_KEY_ENV,
            },
        }
    )
    path = tmp_path / "relay-registry.json"
    path.write_text(json.dumps({"version": "test", "models": models}), encoding="utf-8")
    return path


def _settings(tmp_path: Path, registry_path: Path) -> Settings:
    return Settings(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        model_registry_path=str(registry_path),
        service_token=SERVICE_TOKEN,
        auth_enabled=True,
    )


@pytest.fixture()
def upstream():
    server = _UpstreamServer()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def relay_client(tmp_path: Path, upstream: _UpstreamServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(UPSTREAM_KEY_ENV, "upstream-secret")
    monkeypatch.setenv("HEART_RELAY_TEST_UPSTREAM_BASE_URL", f"{upstream.base_url}/provider/v1")
    registry_path = _registry_file(tmp_path, upstream.base_url)
    with TestClient(create_app(_settings(tmp_path, registry_path))) as client:
        yield client


def _service_headers(**extra: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {SERVICE_TOKEN}",
        "X-Tenant-Id": "right-hand",
        "X-User-Id": "42",
    }
    headers.update(extra)
    return headers


@pytest.mark.parametrize("route_key", MODALITY_ROUTES)
def test_relay_forwards_all_modalities_without_leaking_service_identity(
    relay_client: TestClient,
    upstream: _UpstreamServer,
    route_key: str,
) -> None:
    response = relay_client.post(
        f"/api/v1/upstream/{route_key}/chat/completions?purpose=relay-test",
        headers=_service_headers(
            **{
                "X-Custom-Trace": "trace-1",
                "X-Heart-Debug": "drop-me",
                "Content-Type": "application/json",
            }
        ),
        content=b'{"model":"m","messages":[]}',
    )
    assert response.status_code == 201, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-upstream-echo"] == "yes"
    assert response.json()["method"] == "POST"

    captured = upstream.requests[-1]
    assert captured["method"] == "POST"
    assert captured["path"] == "/provider/v1/chat/completions?purpose=relay-test"
    assert captured["body"] == b'{"model":"m","messages":[]}'
    assert captured["headers"]["authorization"] == "Bearer upstream-secret"
    assert captured["headers"]["x-upstream-route"] == "relay-test"
    assert captured["headers"]["x-custom-trace"] == "trace-1"
    assert captured["headers"]["content-type"] == "application/json"
    assert "x-tenant-id" not in captured["headers"]
    assert "x-user-id" not in captured["headers"]
    assert "x-heart-debug" not in captured["headers"]
    assert "tenant_id" not in captured["path"]
    assert "user_id" not in captured["path"]




def test_relay_forwards_route_key_containing_slash_with_percent_encoded_path(
    relay_client: TestClient, upstream: _UpstreamServer
) -> None:
    response = relay_client.post(
        "/api/v1/upstream/tencent%3Adeepseek%2Fdeepseek-flash/chat/completions?purpose=slash-relay",
        headers=_service_headers(**{"Content-Type": "application/json"}),
        content=b'{"model":"deepseek-flash","messages":[]}',
    )
    assert response.status_code == 201, response.text
    captured = upstream.requests[-1]
    assert captured["method"] == "POST"
    assert captured["path"] == "/provider/v1/chat/completions?purpose=slash-relay"
    assert captured["headers"]["x-upstream-route"] == "slash-route-test"
    assert captured["body"] == b'{"model":"deepseek-flash","messages":[]}'
    assert response.json()["echo"] == "/provider/v1/chat/completions?purpose=slash-relay"


def test_relay_route_allows_unencoded_slash_in_route_key(
    relay_client: TestClient, upstream: _UpstreamServer
) -> None:
    response = relay_client.get(
        "/api/v1/upstream/tencent:deepseek/deepseek-flash/models",
        headers=_service_headers(),
    )
    assert response.status_code == 201, response.text
    assert upstream.requests[-1]["path"] == "/provider/v1/models"


def test_relay_supports_get_query_forwarding_and_streaming(
    relay_client: TestClient, upstream: _UpstreamServer
) -> None:
    get_response = relay_client.get(
        "/api/v1/upstream/right-hand.text.relay-test/models?purpose=lookup",
        headers=_service_headers(),
    )
    assert get_response.status_code == 201, get_response.text
    assert upstream.requests[-1]["method"] == "GET"
    assert upstream.requests[-1]["path"].endswith("/provider/v1/models?purpose=lookup")

    stream = relay_client.get(
        "/api/v1/upstream/right-hand.video.relay-test/stream",
        headers=_service_headers(),
    )
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.text == "data: one\n\ndata: two\n\n"


def test_relay_reads_upstream_base_url_from_environment(
    relay_client: TestClient, upstream: _UpstreamServer
) -> None:
    registry = relay_client.get("/api/v1/models/registry", headers=_service_headers()).json()
    items = {item["route_key"]: item for item in registry["models"]}
    assert items["right-hand.text.relay-env"]["relay_ready"] is True

    response = relay_client.post(
        "/api/v1/upstream/right-hand.text.relay-env/env-models",
        headers=_service_headers(),
        content=b"{}",
    )
    assert response.status_code == 201, response.text
    assert upstream.requests[-1]["path"] == "/provider/v1/env-models"


def test_relay_errors_for_unknown_route_unconfigured_route_and_missing_credentials(
    relay_client: TestClient,
    tmp_path: Path,
    upstream: _UpstreamServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unknown = relay_client.post(
        "/api/v1/upstream/right-hand.text.unknown/models", headers=_service_headers()
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "route_key_not_found"

    unconfigured = relay_client.post(
        "/api/v1/upstream/right-hand.text.no-upstream/models", headers=_service_headers()
    )
    assert unconfigured.status_code == 503
    assert unconfigured.json()["error"]["code"] == "upstream_not_configured"

    missing_dir = tmp_path / "missing"
    missing_dir.mkdir()
    registry_path = _registry_file(missing_dir, upstream.base_url)
    missing_settings = _settings(missing_dir, registry_path)
    monkeypatch.delenv(UPSTREAM_KEY_ENV, raising=False)
    with TestClient(create_app(missing_settings)) as client:
        missing = client.post(
            "/api/v1/upstream/right-hand.text.relay-test/models",
            headers=_service_headers(),
            content=b"{}",
        )
        assert missing.status_code == 503
        assert missing.json()["error"]["code"] == "upstream_credentials_missing"


def test_relay_requires_service_authentication(relay_client: TestClient) -> None:
    response = relay_client.post(
        "/api/v1/upstream/right-hand.text.relay-test/models",
        headers={"X-Tenant-Id": "right-hand", "X-User-Id": "42"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth_required"


def test_registry_api_hides_upstream_config_and_exposes_relay_ready(
    relay_client: TestClient,
) -> None:
    response = relay_client.get("/api/v1/models/registry", headers=_service_headers())
    assert response.status_code == 200
    items = {item["route_key"]: item for item in response.json()["models"]}
    configured = items["right-hand.text.relay-test"]
    assert configured["relay_ready"] is True
    assert "upstream" not in configured
    assert "api_key_env" not in configured
    assert items["right-hand.text.no-upstream"]["relay_ready"] is False

def test_relay_propagates_child_traceparent_and_returns_server_trace(
    relay_client: TestClient, upstream: _UpstreamServer
) -> None:
    trace_id = "3" * 32
    inbound_parent = "4" * 16
    response = relay_client.post(
        "/api/v1/upstream/right-hand.text.relay-test/chat/completions",
        headers=_service_headers(
            **{
                "Content-Type": "application/json",
                "traceparent": f"00-{trace_id}-{inbound_parent}-01",
                "tracestate": "heart=test",
            }
        ),
        content=b'{"model":"m","messages":[]}',
    )
    assert response.status_code == 201, response.text
    server_parent = response.headers["traceparent"]
    assert server_parent.startswith(f"00-{trace_id}-") and server_parent.endswith("-01")
    server_span = server_parent.split("-")[2]
    assert server_span != inbound_parent
    forwarded = upstream.requests[-1]["headers"]["traceparent"]
    downstream = forwarded.split("-")
    assert downstream[0] == "00" and downstream[1] == trace_id and downstream[2] != server_span
    assert downstream[3] == "01"
    assert upstream.requests[-1]["headers"]["tracestate"] == "heart=test"
