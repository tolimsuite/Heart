"""BrainID OIDC authentication and signed sessions for Heart."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.domain.errors import GatewayError

SESSION_COOKIE_NAME = "heart_admin_session"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _jwt_payload(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        value = json.loads(_b64url_decode(payload))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


class BrainIdOidcService:
    """Discovery, login state, and signed BrainID principal sessions."""

    def __init__(self, settings: Any, db: Any | None = None) -> None:
        self.settings = settings
        self.db = db
        self._states: dict[str, float] = {}
        self._discovery_cache: dict[str, Any] | None = None

    @property
    def configured(self) -> bool:
        return bool(
            str(getattr(self.settings, "brainid_oidc_issuer", "") or "").strip()
            and str(getattr(self.settings, "brainid_oidc_client_id", "") or "").strip()
            and str(getattr(self.settings, "brainid_oidc_client_secret", "") or "").strip()
        )

    def _require_configured(self) -> None:
        if not self.configured:
            raise GatewayError(
                "BrainID OIDC is not configured",
                code="brainid_oidc_not_configured",
                status_code=503,
            )

    def discovery(self) -> dict[str, Any]:
        self._require_configured()
        if self._discovery_cache is not None:
            return self._discovery_cache
        issuer = str(self.settings.brainid_oidc_issuer).strip().rstrip("/")
        url = f"{issuer}/.well-known/openid-configuration"
        try:
            response = httpx.get(url, timeout=10.0)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise GatewayError(
                "BrainID OIDC discovery failed",
                code="brainid_oidc_discovery_failed",
                status_code=502,
                details={"reason": type(exc).__name__},
            ) from exc
        if not isinstance(payload, dict) or not payload.get("authorization_endpoint"):
            raise GatewayError(
                "BrainID OIDC discovery response is invalid",
                code="brainid_oidc_discovery_invalid",
                status_code=502,
            )
        self._discovery_cache = payload
        return payload

    def build_login_url(self, redirect_uri: str) -> str:
        endpoints = self.discovery()
        state = secrets.token_urlsafe(32)
        ttl = max(30, int(getattr(self.settings, "brainid_oidc_state_ttl_seconds", 300)))
        now = int(time.time())
        expiry = now + ttl
        if self.db is not None:
            self.db.execute(
                "DELETE FROM oidc_login_state WHERE expires_at <= ?", (now,)
            )
            self.db.execute(
                "INSERT INTO oidc_login_state (state, expires_at, created_at) "
                "VALUES (?, ?, ?)",
                (state, expiry, now),
            )
        else:
            self._states = {key: value for key, value in self._states.items() if value > now}
            self._states[state] = float(expiry)
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.settings.brainid_oidc_client_id,
                "redirect_uri": redirect_uri,
                "scope": self.settings.brainid_oidc_scopes,
                "state": state,
            }
        )
        separator = "&" if "?" in endpoints["authorization_endpoint"] else "?"
        return f"{endpoints['authorization_endpoint']}{separator}{query}"

    def complete_login(
        self, code: str | None, state: str | None, redirect_uri: str
    ) -> dict[str, Any]:
        self._require_configured()
        if not state:
            raise GatewayError(
                "missing BrainID OIDC state",
                code="brainid_oidc_state_invalid",
                status_code=400,
            )
        now = int(time.time())
        if self.db is not None:
            consumed = self.db.fetchone(
                "DELETE FROM oidc_login_state WHERE state = ? AND expires_at > ? "
                "RETURNING expires_at",
                (state, now),
            )
            valid_state = consumed is not None
        else:
            expiry = self._states.pop(state, None)
            valid_state = expiry is not None and expiry >= now
        if not valid_state:
            raise GatewayError(
                "BrainID OIDC state is invalid or expired",
                code="brainid_oidc_state_invalid",
                status_code=400,
            )
        if not code:
            raise GatewayError(
                "missing BrainID OIDC authorization code",
                code="brainid_oidc_code_missing",
                status_code=400,
            )

        endpoints = self.discovery()
        token_endpoint = endpoints.get("token_endpoint")
        if not token_endpoint:
            raise GatewayError(
                "BrainID OIDC token endpoint is missing",
                code="brainid_oidc_discovery_invalid",
                status_code=502,
            )
        try:
            # BrainID app-scoped OIDC accepts client_secret_basic (HTTP Basic);
            # its token endpoint rejects client_secret_post with 401 invalid_client.
            token_response = httpx.post(
                token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": self.settings.brainid_oidc_client_id,
                },
                auth=(
                    str(self.settings.brainid_oidc_client_id or ""),
                    str(self.settings.brainid_oidc_client_secret or ""),
                ),
                timeout=10.0,
            )
            token_response.raise_for_status()
            token_payload = token_response.json()
        except Exception as exc:
            raise GatewayError(
                "BrainID OIDC token exchange failed",
                code="brainid_oidc_token_exchange_failed",
                status_code=502,
                details={"reason": type(exc).__name__},
            ) from exc

        access_token = str(token_payload.get("access_token") or "")
        claims: dict[str, Any] = {}
        userinfo_endpoint = endpoints.get("userinfo_endpoint")
        if userinfo_endpoint and access_token:
            try:
                userinfo_response = httpx.get(
                    userinfo_endpoint,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=10.0,
                )
                userinfo_response.raise_for_status()
                payload = userinfo_response.json()
                if isinstance(payload, dict):
                    claims = payload
            except Exception as exc:
                raise GatewayError(
                    "BrainID OIDC userinfo request failed",
                    code="brainid_oidc_userinfo_failed",
                    status_code=502,
                    details={"reason": type(exc).__name__},
                ) from exc

        id_token = str(token_payload.get("id_token") or "")
        id_claims = _jwt_payload(id_token)
        for key, value in id_claims.items():
            claims.setdefault(key, value)

        user_type = str(claims.get("usertype") or claims.get("user_type") or "").strip().casefold()
        allow_non_admin = bool(
            getattr(self.settings, "brainid_oidc_allow_non_admin_sessions", False)
        )
        if user_type != "admin":
            if not allow_non_admin:
                raise GatewayError(
                    "BrainID usertype must be admin",
                    code="brainid_admin_required",
                    status_code=403,
                    details={"usertype": user_type or "missing"},
                )
            user_type = user_type or "user"
        subject = str(claims.get("sub") or claims.get("id") or claims.get("username") or "").strip()
        if not subject:
            raise GatewayError(
                "BrainID userinfo is missing a subject",
                code="brainid_oidc_userinfo_invalid",
                status_code=502,
            )
        principal = {
            "sub": subject,
            "username": str(claims.get("preferred_username") or claims.get("username") or subject),
            "name": str(claims.get("name") or claims.get("nickname") or subject),
            "email": str(claims.get("email") or ""),
            "usertype": user_type,
        }
        return {"user": principal, "access_token": self._issue_session(principal)}

    def _session_secret(self) -> bytes:
        secret = str(getattr(self.settings, "admin_session_secret", "") or "")
        if not secret:
            secret = str(getattr(self.settings, "brainid_oidc_client_secret", "") or "")
        if not secret:
            raise GatewayError(
                "admin session secret is not configured",
                code="admin_session_secret_missing",
                status_code=503,
            )
        return secret.encode("utf-8")

    def _issue_session(self, principal: dict[str, Any]) -> str:
        now = int(time.time())
        ttl = max(60, int(getattr(self.settings, "admin_session_ttl_seconds", 28800)))
        payload = {**principal, "auth_method": "brainid_oidc", "iat": now, "exp": now + ttl}
        body = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        signature = hmac.new(self._session_secret(), body.encode("ascii"), hashlib.sha256).digest()
        return f"{body}.{_b64url(signature)}"

    def verify_session(self, token: str | None) -> dict[str, Any] | None:
        if not token or "." not in token:
            return None
        body, signature = token.rsplit(".", 1)
        try:
            expected = hmac.new(self._session_secret(), body.encode("ascii"), hashlib.sha256).digest()
            if not hmac.compare_digest(signature, _b64url(expected)):
                return None
            payload = json.loads(_b64url_decode(body))
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        user_type = str(payload.get("usertype") or "").casefold()
        allow_non_admin = bool(
            getattr(self.settings, "brainid_oidc_allow_non_admin_sessions", False)
        )
        if user_type != "admin" and not (allow_non_admin and user_type):
            return None
        return payload


__all__ = ["BrainIdOidcService", "SESSION_COOKIE_NAME"]
