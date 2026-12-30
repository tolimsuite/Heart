from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app.core.brainid_oidc import (
    BACKCHANNEL_LOGOUT_EVENT,
    SESSION_COOKIE_NAME,
    BrainIdOidcService,
)
from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
ISSUER = "https://brainid.example/oidc"
CLIENT_ID = "heart-admin"
CALLBACK = "http://testserver/auth/brainid/callback"
JWKS_URL = "https://brainid.example/connect/jwks"
BACKCHANNEL_PATH = "/logout/connect/back-channel/heart-local"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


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
        brainid_oidc_client_id=CLIENT_ID,
        brainid_oidc_client_secret="unit-oidc-secret",
        brainid_oidc_redirect_uri=CALLBACK,
        admin_session_secret="unit-session-secret",
    )
    values.update(overrides)
    return Settings(**values)


def _admin_principal(sub: str = "brainid-admin-1") -> dict[str, str]:
    return {
        "sub": sub,
        "username": "admin",
        "name": "Heart Admin",
        "email": "admin@example.test",
        "usertype": "admin",
    }


def _keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private_key.public_key().public_numbers()
    n = _b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big"))
    e = _b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big"))
    return private_key, {"kty": "RSA", "kid": "brainid-signing-test", "n": n, "e": e}


def _sign_token(
    private_key,
    *,
    kid: str = "brainid-signing-test",
    header_overrides: dict | None = None,
    claims_overrides: dict | None = None,
) -> str:
    header = {"alg": "RS256", "typ": "logout+jwt", "kid": kid}
    claims = {
        "iss": ISSUER,
        "aud": ["heart-local-app", CLIENT_ID],
        "iat": int(time.time()),
        "jti": "logout-jti-1",
        "event": "logout",
        "sub": "brainid-admin-1",
        "sid": "brainid-sid-1",
        "events": {BACKCHANNEL_LOGOUT_EVENT: {}},
    }
    if header_overrides:
        header.update(header_overrides)
    if claims_overrides:
        claims.update(claims_overrides)
    header_part = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header_part}.{payload_part}.{_b64url(signature)}"


def _install_jwks(monkeypatch: pytest.MonkeyPatch, jwk: dict) -> None:
    def fake_get(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == JWKS_URL:
            return httpx.Response(200, json={"keys": [jwk]}, request=request)
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(httpx, "get", fake_get)


def _post_logout(client: TestClient, token: str, path: str = BACKCHANNEL_PATH):
    return client.post(
        path,
        content=token,
        headers={"Content-Type": "application/jwt"},
    )


def _unsigned_id_token(claims: dict) -> str:
    header_part = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    payload_part = _b64url(json.dumps(claims).encode("utf-8"))
    return f"{header_part}.{payload_part}.signed-by-brainid"


def test_backchannel_logout_revokes_matching_brainid_sid_session(
    monkeypatch, tmp_path: Path
) -> None:
    private_key, jwk = _keypair()
    _install_jwks(monkeypatch, jwk)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        service = app.state.container.brainid_oidc
        session = service._issue_session(
            _admin_principal(), brainid_sid="brainid-sid-1"
        )
        client.cookies.set(SESSION_COOKIE_NAME, session)
        assert client.get("/auth/session").json() == {"authenticated": True}
        assert client.get("/api/v1/models/registry").status_code == 200

        token = _sign_token(private_key)
        response = _post_logout(client, token)
        assert response.status_code == 200
        assert response.content == b""
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/auth/session").json() == {"authenticated": False}
        assert client.get("/api/v1/models/registry").status_code == 401

        repeated = _post_logout(client, token, path=f"{BACKCHANNEL_PATH}/")
        assert repeated.status_code == 200
        rows = app.state.container.db.fetchall(
            "SELECT kind, value, revoked_before, expires_at FROM oidc_logout_revocation "
            "ORDER BY kind"
        )
        assert [(row["kind"], row["value"]) for row in rows] == [
            ("sid", "brainid-sid-1"),
            ("sub", "brainid-admin-1"),
        ]


def test_backchannel_logout_revokes_legacy_session_by_subject_and_iat(
    monkeypatch, tmp_path: Path
) -> None:
    private_key, jwk = _keypair()
    _install_jwks(monkeypatch, jwk)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        service = app.state.container.brainid_oidc
        legacy = service._issue_session(_admin_principal())
        other = service._issue_session(_admin_principal("other-admin"))
        client.cookies.set(SESSION_COOKIE_NAME, legacy)
        assert client.get("/auth/session").json() == {"authenticated": True}

        response = _post_logout(client, _sign_token(private_key))
        assert response.status_code == 200
        assert client.get("/auth/session").json() == {"authenticated": False}

        client.cookies.set(SESSION_COOKIE_NAME, other)
        assert client.get("/auth/session").json() == {"authenticated": True}


@pytest.mark.parametrize(
    "case",
    [
        "bad_signature",
        "missing_events",
        "wrong_audience",
        "expired_iat",
        "future_iat",
        "wrong_issuer",
        "wrong_algorithm",
        "missing_jti",
        "missing_sub",
        "missing_sid",
    ],
)
def test_backchannel_logout_rejects_invalid_tokens(
    monkeypatch, tmp_path: Path, case: str
) -> None:
    private_key, jwk = _keypair()
    _install_jwks(monkeypatch, jwk)
    now = int(time.time())
    header_overrides = None
    claims_overrides = None
    if case == "missing_events":
        claims_overrides = {"events": {}}
    elif case == "wrong_audience":
        claims_overrides = {"aud": ["other-app", "other-client"]}
    elif case == "expired_iat":
        claims_overrides = {"iat": now - 301}
    elif case == "future_iat":
        claims_overrides = {"iat": now + 120}
    elif case == "wrong_issuer":
        claims_overrides = {"iss": "https://evil.example/oidc"}
    elif case == "wrong_algorithm":
        header_overrides = {"alg": "none"}
    elif case == "missing_jti":
        claims_overrides = {"jti": ""}
    elif case == "missing_sub":
        claims_overrides = {"sub": ""}
    elif case == "missing_sid":
        claims_overrides = {"sid": ""}
    token = _sign_token(
        private_key,
        header_overrides=header_overrides,
        claims_overrides=claims_overrides,
    )
    if case == "bad_signature":
        token = f"{token[:-4]}AAAA"

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        response = _post_logout(client, token)
        assert response.status_code == 400
        body = response.json()
        assert body["error"]["code"] == "brainid_logout_invalid"
        assert body["error"]["details"] == {}
        assert "eyJ" not in response.text


def test_backchannel_logout_route_validation_and_methods(
    monkeypatch, tmp_path: Path
) -> None:
    private_key, jwk = _keypair()
    _install_jwks(monkeypatch, jwk)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert client.get(BACKCHANNEL_PATH).status_code == 405
        assert _post_logout(client, "not-a-token", path="/logout/connect/back-channel/other").status_code == 404
        wrong_type = client.post(
            BACKCHANNEL_PATH,
            content="abc",
            headers={"Content-Type": "text/plain"},
        )
        assert wrong_type.status_code == 400
        assert wrong_type.json()["error"]["code"] == "brainid_logout_invalid"
        valid = _post_logout(client, _sign_token(private_key))
        assert valid.status_code == 200


def test_session_status_endpoint_reports_boolean_only(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        unauth = client.get("/auth/session")
        assert unauth.status_code == 200
        assert unauth.json() == {"authenticated": False}
        assert unauth.headers["cache-control"] == "no-store"

        service = app.state.container.brainid_oidc
        session = service._issue_session(_admin_principal())
        client.cookies.set(SESSION_COOKIE_NAME, session)
        authenticated = client.get("/auth/session")
        assert authenticated.status_code == 200
        assert authenticated.json() == {"authenticated": True}
        assert authenticated.headers["cache-control"] == "no-store"


def test_login_session_carries_brainid_sid_and_backchannel_revokes_it(
    monkeypatch, tmp_path: Path
) -> None:
    private_key, jwk = _keypair()
    discovery = {
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "end_session_endpoint": f"{ISSUER}/logout",
    }
    id_token = _unsigned_id_token(
        {
            "sub": "brainid-admin-1",
            "sid": "brainid-sid-login",
            "preferred_username": "admin",
            "usertype": "admin",
        }
    )

    def fake_get(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=discovery, request=request)
        if url.endswith("/userinfo"):
            return httpx.Response(
                200,
                json={
                    "sub": "brainid-admin-1",
                    "name": "Heart Admin",
                    "email": "admin@example.test",
                    "usertype": "admin",
                },
                request=request,
            )
        if url == JWKS_URL:
            return httpx.Response(200, json={"keys": [jwk]}, request=request)
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url: str, **_: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        assert url.endswith("/token")
        return httpx.Response(
            200,
            json={"access_token": "oidc-access-token", "id_token": id_token},
            request=request,
        )

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        login = client.get("/auth/brainid/login", follow_redirects=False)
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
        callback = client.get(
            "/auth/brainid/callback",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302
        session_cookie = callback.cookies.get(SESSION_COOKIE_NAME)
        assert session_cookie
        assert id_token not in session_cookie
        claims = app.state.container.brainid_oidc.verify_session(session_cookie)
        assert claims is not None
        assert claims["brainid_sid"] == "brainid-sid-login"
        assert client.get("/auth/session").json() == {"authenticated": True}

        token = _sign_token(private_key, claims_overrides={"sid": "brainid-sid-login"})
        assert _post_logout(client, token).status_code == 200
        assert client.get("/auth/session").json() == {"authenticated": False}
        assert client.get("/api/v1/models/registry").status_code == 401


def test_logout_token_signature_is_checked_with_platform_jwks_url(
    monkeypatch, tmp_path: Path
) -> None:
    private_key, jwk = _keypair()
    requested: list[str] = []

    def fake_get(url: str, **_: object) -> httpx.Response:
        requested.append(url)
        request = httpx.Request("GET", url)
        return httpx.Response(200, json={"keys": [jwk]}, request=request)

    monkeypatch.setattr(httpx, "get", fake_get)
    service = BrainIdOidcService(_settings(tmp_path))
    claims = service.verify_logout_token(_sign_token(private_key))
    assert claims["sid"] == "brainid-sid-1"
    assert requested == [JWKS_URL]
