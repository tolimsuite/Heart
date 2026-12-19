from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.brainid_oidc import BrainIdOidcService
from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.errors import GatewayError


ROOT = Path(__file__).resolve().parents[2]
ISSUER = "https://brainid.example/oidc"
CALLBACK = "http://testserver/auth/brainid/callback"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "memory_gateway.db",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        auth_enabled=True,
        brainid_oidc_issuer=ISSUER,
        brainid_oidc_client_id="heart-admin",
        brainid_oidc_client_secret="unit-oidc-secret",
        brainid_oidc_redirect_uri=CALLBACK,
        brainid_oidc_success_redirect_uri="/health",
        admin_session_secret="unit-session-secret",
    )
    values.update(overrides)
    return Settings(**values)


def _fake_oidc(monkeypatch: pytest.MonkeyPatch, *, usertype: str = "admin", field: str = "usertype") -> None:
    discovery = {
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
    }

    def fake_get(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=discovery, request=request)
        if url.endswith("/userinfo"):
            return httpx.Response(
                200,
                json={"sub": "brainid-admin-1", "name": "Heart Admin", "email": "admin@example.test", field: usertype},
                request=request,
            )
        raise AssertionError(f"unexpected OIDC GET {url}")

    def fake_post(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        assert url.endswith("/token")
        return httpx.Response(200, json={"access_token": "oidc-access-token"}, request=request)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)


def _state_from_login_url(url: str) -> str:
    query = parse_qs(urlparse(url).query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["heart-admin"]
    return query["state"][0]


def test_brainid_oidc_accepts_a_normal_user_session(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype="user")
    service = BrainIdOidcService(_settings(tmp_path))
    state = _state_from_login_url(service.build_login_url(CALLBACK))
    result = service.complete_login("authorization-code", state, CALLBACK)
    claims = service.verify_session(result["access_token"])
    assert claims is not None
    assert claims["usertype"] == "user"
    assert claims["sub"] == "brainid-admin-1"


def test_brainid_oidc_admin_flow_issues_working_session(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype=" Admin ")
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/v1/models/registry").json()["error"]["code"] == "auth_required"
        login = client.get("/auth/brainid/login", follow_redirects=False)
        assert login.status_code == 302
        location = login.headers["location"]
        assert location.startswith(f"{ISSUER}/authorize?")
        state = _state_from_login_url(location)
        callback = client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302, callback.text
        assert callback.headers["location"] == "/health"
        assert callback.cookies.get("heart_admin_session")
        assert client.get("/api/v1/models/registry").status_code == 200
        assert client.get("/api/v1/policies").status_code == 200
        logout = client.post("/auth/logout")
        assert logout.status_code == 200
        assert client.get("/api/v1/models/registry").json()["error"]["code"] == "auth_required"


def test_brainid_oidc_user_type_alias_is_accepted(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype="admin", field="user_type")
    service = BrainIdOidcService(_settings(tmp_path))
    state = _state_from_login_url(service.build_login_url(CALLBACK))
    result = service.complete_login("authorization-code", state, CALLBACK)
    claims = service.verify_session(result["access_token"])
    assert claims is not None
    assert claims["usertype"] == "admin"
    assert claims["auth_method"] == "brainid_oidc"
    assert claims["sub"] == "brainid-admin-1"


def test_brainid_oidc_non_admin_uses_ai_api_but_not_admin_config(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype="user")
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        login = client.get("/auth/brainid/login", follow_redirects=False)
        state = _state_from_login_url(login.headers["location"])
        callback = client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302
        assert callback.cookies.get("heart_admin_session")
        assert client.get("/api/v1/models/registry").status_code == 200
        generation = client.post(
            "/api/v1/generation/tasks", json={"raw_prompt": "a quiet lake at sunrise"}
        )
        assert generation.status_code == 200, generation.text
        denied = client.get("/api/v1/policies")
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"


def test_brainid_oidc_state_is_single_use(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch)
    service = BrainIdOidcService(_settings(tmp_path))
    state = _state_from_login_url(service.build_login_url(CALLBACK))
    assert service.complete_login("code", state, CALLBACK)["access_token"]
    with pytest.raises(GatewayError) as excinfo:
        service.complete_login("code", state, CALLBACK)
    assert excinfo.value.code == "brainid_oidc_state_invalid"


def test_service_token_opens_ai_api_but_not_admin_config(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, service_token="unit-service-token"))
    with TestClient(app) as client:
        assert client.get("/api/v1/models/registry").status_code == 401
        allowed = client.get(
            "/api/v1/models/registry",
            headers={"Authorization": "Bearer unit-service-token"},
        )
        assert allowed.status_code == 200
        denied = client.get(
            "/api/v1/policies",
            headers={"Authorization": "Bearer unit-service-token"},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"
