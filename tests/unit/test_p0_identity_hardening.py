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
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]
ISSUER = "https://brainid.example/oidc"
CALLBACK = "http://testserver/auth/brainid/callback"


def _settings(base: Path, **overrides) -> Settings:
    data = base / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "oidc.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def _fake_oidc(monkeypatch: pytest.MonkeyPatch, *, usertype: str = "admin") -> None:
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
                json={"sub": "brainid-admin-1", "name": "Admin", "usertype": usertype},
                request=request,
            )
        raise AssertionError("unexpected GET")

    def fake_post(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        return httpx.Response(200, json={"access_token": "access"}, request=request)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)


def test_oidc_state_is_shared_in_database_and_single_use(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch)
    settings = _settings(
        tmp_path,
        auth_enabled=True,
        brainid_oidc_issuer=ISSUER,
        brainid_oidc_client_id="heart-admin",
        brainid_oidc_client_secret="unit-oidc-secret",
        brainid_oidc_redirect_uri=CALLBACK,
        admin_session_secret="unit-session-secret",
    )
    db = Database(settings.db_path)
    db.init_schema()
    first = BrainIdOidcService(settings, db=db)
    second = BrainIdOidcService(settings, db=db)
    state = parse_qs(urlparse(first.build_login_url(CALLBACK)).query)["state"][0]
    row = db.fetchone("SELECT state FROM oidc_login_state WHERE state = ?", (state,))
    assert row is not None

    result = second.complete_login("code-1", state, CALLBACK)
    assert result["user"]["sub"] == "brainid-admin-1"
    assert db.fetchone("SELECT state FROM oidc_login_state WHERE state = ?", (state,)) is None
    with pytest.raises(GatewayError) as excinfo:
        first.complete_login("code-1", state, CALLBACK)
    assert excinfo.value.code == "brainid_oidc_state_invalid"


def test_oidc_session_cannot_override_tenant_on_ai_api_but_service_token_can(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        auth_enabled=True,
        service_token="unit-service-token",
        brainid_oidc_issuer=ISSUER,
        brainid_oidc_client_id="heart-admin",
        brainid_oidc_client_secret="unit-oidc-secret",
        admin_session_secret="unit-session-secret",
        callback_signing_secret="unit-callback-secret",
    )
    app = create_app(settings)
    with TestClient(app) as client:
        container = app.state.container
        token = container.brainid_oidc._issue_session(
            {
                "sub": "brainid-admin-1",
                "username": "admin",
                "name": "Admin",
                "email": "admin@example.test",
                "usertype": "admin",
            }
        )
        client.cookies.set("heart_admin_session", token)
        ok = client.get("/api/v1/models/registry")
        assert ok.status_code == 200
        denied = client.get(
            "/api/v1/models/registry",
            headers={"X-Tenant-Id": "tenant_other"},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "identity_scope_forbidden"
        admin_config = client.get(
            "/api/v1/policies",
            headers={"X-Tenant-Id": "tenant_other"},
        )
        assert admin_config.status_code == 200

        service = client.get(
            "/api/v1/models/registry",
            headers={
                "Authorization": "Bearer unit-service-token",
                "X-Tenant-Id": "tenant_other",
            },
        )
        assert service.status_code == 200


def test_optional_non_admin_oidc_session_is_read_only_for_ai_api(monkeypatch, tmp_path: Path) -> None:
    _fake_oidc(monkeypatch, usertype="user")
    settings = _settings(
        tmp_path,
        auth_enabled=True,
        brainid_oidc_issuer=ISSUER,
        brainid_oidc_client_id="heart-user",
        brainid_oidc_client_secret="unit-oidc-secret",
        brainid_oidc_redirect_uri=CALLBACK,
        brainid_oidc_success_redirect_uri="/health",
        admin_session_secret="unit-session-secret",
        brainid_oidc_allow_non_admin_sessions=True,
    )
    with TestClient(create_app(settings)) as client:
        login = client.get("/auth/brainid/login", follow_redirects=False)
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
        callback = client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302, callback.text
        assert client.get("/api/v1/models/registry").status_code == 200
        assert client.get(
            "/api/v1/models/registry", headers={"X-Tenant-Id": "tenant_other"}
        ).json()["error"]["code"] == "identity_scope_forbidden"
        denied = client.get("/api/v1/policies")
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "admin_required"
