from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.brainid_oidc import SESSION_COOKIE_NAME, BrainIdOidcService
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


def _fake_oidc(
    monkeypatch: pytest.MonkeyPatch,
    *,
    usertype: str = "admin",
    field: str = "usertype",
    id_token: str = "unit-id-token",
) -> None:
    discovery = {
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "end_session_endpoint": f"{ISSUER}/logout",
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
        payload = {"access_token": "oidc-access-token"}
        if id_token:
            payload["id_token"] = id_token
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)


def _state_from_login_url(url: str) -> str:
    query = parse_qs(urlparse(url).query)
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["heart-admin"]
    return query["state"][0]


def test_brainid_oidc_rejects_non_admin_usertype(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype="user")
    service = BrainIdOidcService(_settings(tmp_path))
    state = _state_from_login_url(service.build_login_url(CALLBACK))
    with pytest.raises(GatewayError) as excinfo:
        service.complete_login("authorization-code", state, CALLBACK)
    assert excinfo.value.code == "brainid_admin_required"
    assert excinfo.value.status_code == 403
    assert service.verify_session("not-a-token") is None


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
        body = logout.json()
        assert body["ok"] is True
        logout_url = urlparse(body["logout_url"])
        assert f"{logout_url.scheme}://{logout_url.netloc}{logout_url.path}" == f"{ISSUER}/logout"
        query = parse_qs(logout_url.query)
        assert query["id_token_hint"] == ["unit-id-token"]
        assert query["client_id"] == ["heart-admin"]
        assert query["post_logout_redirect_uri"] == ["http://testserver/"]
        assert client.get("/api/v1/models/registry").json()["error"]["code"] == "auth_required"


def test_logout_without_id_token_uses_plain_brainid_logout(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, id_token="")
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
        logout = client.post("/auth/logout")
        assert logout.status_code == 200
        assert logout.json() == {"ok": True, "logout_url": f"{ISSUER}/logout"}
        assert client.get("/api/v1/models/registry").status_code == 401


def test_logout_with_invalid_session_cookie_falls_back_to_plain_brainid_logout(
    monkeypatch, tmp_path: Path
) -> None:
    _fake_oidc(monkeypatch)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        logout = client.post(
            "/auth/logout",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}=bad"},
        )
        assert logout.status_code == 200
        assert logout.json() == {"ok": True, "logout_url": f"{ISSUER}/logout"}
        deleted = [
            value
            for value in logout.headers.get_list("set-cookie")
            if value.startswith(f"{SESSION_COOKIE_NAME}=")
        ]
        assert deleted
        assert "Max-Age=0" in deleted[0]


def test_logout_uses_explicit_post_logout_redirect_uri(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch)
    app = create_app(
        _settings(
            tmp_path,
            brainid_oidc_post_logout_redirect_uri="http://testserver/logged-out",
        )
    )
    with TestClient(app) as client:
        login = client.get("/auth/brainid/login", follow_redirects=False)
        state = _state_from_login_url(login.headers["location"])
        client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        logout = client.post("/auth/logout")
        assert logout.status_code == 200
        query = parse_qs(urlparse(logout.json()["logout_url"]).query)
        assert query["post_logout_redirect_uri"] == ["http://testserver/logged-out"]


def test_id_token_is_stored_server_side_and_consumed_once(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, id_token="unit-id-token")
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        login = client.get("/auth/brainid/login", follow_redirects=False)
        state = _state_from_login_url(login.headers["location"])
        callback = client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        session_cookie = callback.cookies.get("heart_admin_session")
        assert session_cookie
        assert "unit-id-token" not in session_cookie
        db = app.state.container.db
        stored = db.fetchone("SELECT id_token FROM oidc_logout_session")
        assert stored is not None
        assert stored["id_token"] == "unit-id-token"

        logout = client.post("/auth/logout")
        assert logout.status_code == 200
        query = parse_qs(urlparse(logout.json()["logout_url"]).query)
        assert query["id_token_hint"] == ["unit-id-token"]
        assert db.fetchone("SELECT id_token FROM oidc_logout_session") is None

        replay = client.post(
            "/auth/logout",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={session_cookie}"},
        )
        assert replay.status_code == 200
        assert replay.json() == {"ok": True, "logout_url": f"{ISSUER}/logout"}


def test_logout_url_uses_in_memory_id_token_when_no_database(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch)
    service = BrainIdOidcService(_settings(tmp_path))
    state = _state_from_login_url(service.build_login_url(CALLBACK))
    result = service.complete_login("authorization-code", state, CALLBACK)
    logout_url = urlparse(service.build_logout_url(result["access_token"]))
    assert f"{logout_url.scheme}://{logout_url.netloc}{logout_url.path}" == f"{ISSUER}/logout"
    query = parse_qs(logout_url.query)
    assert query["id_token_hint"] == ["unit-id-token"]
    assert query["client_id"] == ["heart-admin"]
    assert query["post_logout_redirect_uri"] == ["http://testserver/"]
    assert service.build_logout_url(result["access_token"]) == f"{ISSUER}/logout"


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


def test_brainid_oidc_non_admin_callback_is_forbidden(monkeypatch, tmp_path: Path) -> None:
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
        assert callback.status_code == 403
        assert callback.json()["error"]["code"] == "brainid_admin_required"
        assert client.get("/api/v1/models/registry").status_code == 401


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
