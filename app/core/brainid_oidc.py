"""BrainID OIDC authentication and signed sessions for Heart."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.domain.errors import GatewayError

SESSION_COOKIE_NAME = "heart_admin_session"
BACKCHANNEL_LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
LOGOUT_TOKEN_MAX_AGE_SECONDS = 300
LOGOUT_TOKEN_FUTURE_SKEW_SECONDS = 60
LOGOUT_TOKEN_MAX_LENGTH = 16_384
LOGOUT_JWKS_CACHE_SECONDS = 300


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
        self._logout_tokens: dict[str, tuple[str, float]] = {}
        self._revocations: dict[tuple[str, str], tuple[int, int]] = {}
        self._discovery_cache: dict[str, Any] | None = None
        self._jwks_cache: tuple[float, dict[str, Any]] | None = None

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
        brainid_sid = str(id_claims.get("sid") or "").strip()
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
        return {
            "user": principal,
            "access_token": self._issue_session(
                principal,
                id_token=id_token,
                brainid_sid=brainid_sid or None,
            ),
        }

    def _store_logout_token(
        self, session_id: str, id_token: str, expires_at: int
    ) -> None:
        now = int(time.time())
        if self.db is not None:
            self.db.execute(
                "DELETE FROM oidc_logout_session WHERE expires_at <= ?", (now,)
            )
            self.db.execute(
                "INSERT INTO oidc_logout_session "
                "(session_id, id_token, expires_at, created_at) "
                "VALUES (?, ?, ?, ?)",
                (session_id, id_token, int(expires_at), now),
            )
            return
        self._logout_tokens = {
            key: value for key, value in self._logout_tokens.items() if value[1] > now
        }
        self._logout_tokens[session_id] = (id_token, float(expires_at))

    def _consume_logout_token(self, session_id: str) -> str | None:
        now = int(time.time())
        if self.db is not None:
            row = self.db.fetchone(
                "SELECT id_token, expires_at FROM oidc_logout_session "
                "WHERE session_id = ?",
                (session_id,),
            )
            self.db.execute(
                "DELETE FROM oidc_logout_session WHERE session_id = ?", (session_id,)
            )
            if row is None:
                return None
            token = str(row.get("id_token") or "")
            expires_at = int(row.get("expires_at") or 0)
        else:
            entry = self._logout_tokens.pop(session_id, None)
            if entry is None:
                return None
            token = entry[0]
            expires_at = int(entry[1])
        if not token or expires_at <= now:
            return None
        return token

    def post_logout_redirect_uri(self) -> str | None:
        explicit = str(
            getattr(self.settings, "brainid_oidc_post_logout_redirect_uri", "") or ""
        ).strip()
        if explicit:
            return explicit
        redirect_uri = str(
            getattr(self.settings, "brainid_oidc_redirect_uri", "") or ""
        ).strip()
        if redirect_uri:
            parts = urlsplit(redirect_uri)
            if parts.scheme in {"http", "https"} and parts.netloc:
                return f"{parts.scheme}://{parts.netloc}/"
        return None

    def build_logout_url(self, session_token: str | None) -> str:
        if not self.configured:
            return "/login"
        try:
            endpoints = self.discovery()
        except GatewayError:
            return "/login"
        end_session_endpoint = str(
            endpoints.get("end_session_endpoint") or ""
        ).strip()
        parsed_endpoint = urlsplit(end_session_endpoint)
        if (
            parsed_endpoint.scheme not in {"http", "https"}
            or not parsed_endpoint.netloc
        ):
            return "/login"

        id_token = ""
        claims = self.verify_session(session_token)
        if claims is not None:
            session_id = str(claims.get("sid") or "").strip()
            if session_id:
                id_token = self._consume_logout_token(session_id) or ""
        if not id_token:
            # BrainID's plain connect/logout clears the central session and
            # redirects to its login page instead of auto-authenticating.
            return end_session_endpoint

        params: dict[str, str] = {
            "id_token_hint": id_token,
            "client_id": str(self.settings.brainid_oidc_client_id or ""),
        }
        post_logout_redirect_uri = self.post_logout_redirect_uri()
        if post_logout_redirect_uri:
            params["post_logout_redirect_uri"] = post_logout_redirect_uri
        separator = "&" if "?" in end_session_endpoint else "?"
        return f"{end_session_endpoint}{separator}{urlencode(params)}"

    def _logout_jwks_uri(self) -> str | None:
        explicit = str(
            getattr(self.settings, "brainid_oidc_logout_jwks_uri", "") or ""
        ).strip()
        if explicit:
            return explicit
        issuer = str(getattr(self.settings, "brainid_oidc_issuer", "") or "").strip()
        if not issuer:
            return None
        parts = urlsplit(issuer)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            return None
        return f"{parts.scheme}://{parts.netloc}/connect/jwks"

    def _logout_public_keys(self, *, refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if (
            not refresh
            and self._jwks_cache is not None
            and now - self._jwks_cache[0] < LOGOUT_JWKS_CACHE_SECONDS
        ):
            return self._jwks_cache[1]
        jwks_uri = self._logout_jwks_uri()
        if not jwks_uri:
            raise GatewayError(
                "BrainID logout JWKS endpoint is not configured",
                code="brainid_logout_jwks_unavailable",
                status_code=503,
            )
        try:
            response = httpx.get(jwks_uri, timeout=10.0)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise GatewayError(
                "BrainID logout JWKS fetch failed",
                code="brainid_logout_jwks_unavailable",
                status_code=503,
            ) from exc
        raw_keys = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(raw_keys, list):
            raise GatewayError(
                "BrainID logout JWKS response is invalid",
                code="brainid_logout_jwks_unavailable",
                status_code=503,
            )
        keys: dict[str, Any] = {}
        for item in raw_keys:
            if not isinstance(item, dict) or item.get("kty") != "RSA":
                continue
            kid = str(item.get("kid") or "").strip()
            modulus = str(item.get("n") or "").strip()
            exponent = str(item.get("e") or "").strip()
            if not kid or not modulus or not exponent:
                continue
            try:
                n = int.from_bytes(_b64url_decode(modulus), "big")
                e = int.from_bytes(_b64url_decode(exponent), "big")
                keys[kid] = rsa.RSAPublicNumbers(e, n).public_key()
            except Exception as exc:
                raise GatewayError(
                    "BrainID logout JWKS key is invalid",
                    code="brainid_logout_jwks_unavailable",
                    status_code=503,
                ) from exc
        if not keys:
            raise GatewayError(
                "BrainID logout JWKS has no usable keys",
                code="brainid_logout_jwks_unavailable",
                status_code=503,
            )
        self._jwks_cache = (now, keys)
        return keys

    @staticmethod
    def _invalid_logout_token() -> GatewayError:
        return GatewayError(
            "BrainID back-channel logout token is invalid",
            code="brainid_logout_invalid",
            status_code=400,
        )

    def verify_logout_token(self, token: str) -> dict[str, Any]:
        self._require_configured()
        raw_token = str(token or "").strip()
        if not raw_token or len(raw_token) > LOGOUT_TOKEN_MAX_LENGTH:
            raise self._invalid_logout_token()
        parts = raw_token.split(".")
        if len(parts) != 3 or any(not part for part in parts):
            raise self._invalid_logout_token()
        try:
            header = json.loads(_b64url_decode(parts[0]))
            claims = json.loads(_b64url_decode(parts[1]))
            signature = _b64url_decode(parts[2])
        except Exception as exc:
            raise self._invalid_logout_token() from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise self._invalid_logout_token()
        if header.get("alg") != "RS256" or header.get("typ") != "logout+jwt":
            raise self._invalid_logout_token()
        kid = str(header.get("kid") or "").strip()
        if not kid:
            raise self._invalid_logout_token()
        keys = self._logout_public_keys()
        public_key = keys.get(kid)
        if public_key is None:
            public_key = self._logout_public_keys(refresh=True).get(kid)
        if public_key is None:
            raise self._invalid_logout_token()
        try:
            public_key.verify(
                signature,
                f"{parts[0]}.{parts[1]}".encode("ascii"),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        except (InvalidSignature, ValueError, TypeError) as exc:
            raise self._invalid_logout_token() from exc

        issuer = str(self.settings.brainid_oidc_issuer or "").strip().rstrip("/")
        token_issuer = str(claims.get("iss") or "").strip().rstrip("/")
        if not issuer or token_issuer != issuer:
            raise self._invalid_logout_token()
        audience = claims.get("aud")
        if isinstance(audience, str):
            audience_values = [audience]
        elif isinstance(audience, list) and all(
            isinstance(item, str) for item in audience
        ):
            audience_values = audience
        else:
            raise self._invalid_logout_token()
        if str(self.settings.brainid_oidc_client_id or "") not in audience_values:
            raise self._invalid_logout_token()
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(
            events.get(BACKCHANNEL_LOGOUT_EVENT), dict
        ):
            raise self._invalid_logout_token()
        if "event" in claims and claims.get("event") != "logout":
            raise self._invalid_logout_token()
        iat = claims.get("iat")
        if isinstance(iat, bool) or not isinstance(iat, int):
            raise self._invalid_logout_token()
        now = int(time.time())
        if (
            iat < now - LOGOUT_TOKEN_MAX_AGE_SECONDS
            or iat > now + LOGOUT_TOKEN_FUTURE_SKEW_SECONDS
        ):
            raise self._invalid_logout_token()
        if "exp" in claims:
            expires = claims.get("exp")
            if isinstance(expires, bool) or not isinstance(expires, int):
                raise self._invalid_logout_token()
            if expires < now:
                raise self._invalid_logout_token()
        for field in ("jti", "sub", "sid"):
            value = claims.get(field)
            if not isinstance(value, str) or not value.strip():
                raise self._invalid_logout_token()
        return claims

    def _prune_revocations(self, now: int) -> None:
        if self.db is not None:
            self.db.execute(
                "DELETE FROM oidc_logout_revocation WHERE expires_at <= ?", (now,)
            )
            return
        self._revocations = {
            key: value
            for key, value in self._revocations.items()
            if value[1] > now
        }

    def _record_revocation(
        self,
        kind: str,
        value: str,
        revoked_before: int,
        expires_at: int,
        now: int,
    ) -> None:
        if self.db is not None:
            self.db.execute(
                "INSERT INTO oidc_logout_revocation "
                "(kind, value, revoked_before, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (kind, value) DO UPDATE SET "
                "revoked_before = CASE WHEN excluded.revoked_before > revoked_before "
                "THEN excluded.revoked_before ELSE revoked_before END, "
                "expires_at = CASE WHEN excluded.expires_at > expires_at "
                "THEN excluded.expires_at ELSE expires_at END",
                (kind, value, int(revoked_before), int(expires_at), now),
            )
            return
        existing = self._revocations.get((kind, value))
        if existing is not None:
            revoked_before = max(revoked_before, existing[0])
            expires_at = max(expires_at, existing[1])
        self._revocations[(kind, value)] = (revoked_before, expires_at)

    def process_backchannel_logout(self, token: str) -> None:
        claims = self.verify_logout_token(token)
        now = int(time.time())
        issued_at = int(claims["iat"])
        ttl = max(60, int(getattr(self.settings, "admin_session_ttl_seconds", 28800)))
        expires_at = max(now, issued_at) + ttl + 300
        subject = str(claims["sub"]).strip()
        sid = str(claims["sid"]).strip()
        self._prune_revocations(now)
        self._record_revocation("sid", sid, issued_at, expires_at, now)
        self._record_revocation("sub", subject, issued_at, expires_at, now)

    def _is_session_revoked(self, payload: dict[str, Any], now: int) -> bool:
        brainid_sid = str(payload.get("brainid_sid") or "").strip()
        if brainid_sid:
            if self.db is not None:
                row = self.db.fetchone(
                    "SELECT 1 AS hit FROM oidc_logout_revocation "
                    "WHERE kind = 'sid' AND value = ? AND expires_at > ?",
                    (brainid_sid, now),
                )
                return row is not None
            entry = self._revocations.get(("sid", brainid_sid))
            return bool(entry and entry[1] > now)
        subject = str(payload.get("sub") or "").strip()
        issued_at = int(payload.get("iat") or 0)
        if not subject or not issued_at:
            return False
        if self.db is not None:
            row = self.db.fetchone(
                "SELECT 1 AS hit FROM oidc_logout_revocation "
                "WHERE kind = 'sub' AND value = ? AND expires_at > ? "
                "AND revoked_before >= ?",
                (subject, now, issued_at),
            )
            return row is not None
        entry = self._revocations.get(("sub", subject))
        return bool(entry and entry[1] > now and entry[0] >= issued_at)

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

    def _issue_session(
        self,
        principal: dict[str, Any],
        *,
        id_token: str | None = None,
        brainid_sid: str | None = None,
    ) -> str:
        now = int(time.time())
        ttl = max(60, int(getattr(self.settings, "admin_session_ttl_seconds", 28800)))
        expiry = now + ttl
        session_id = secrets.token_urlsafe(24)
        if id_token:
            self._store_logout_token(session_id, id_token, expiry)
        payload = {
            **principal,
            "auth_method": "brainid_oidc",
            "iat": now,
            "exp": expiry,
            "sid": session_id,
        }
        if brainid_sid:
            payload["brainid_sid"] = brainid_sid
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
        now = int(time.time())
        if int(payload.get("exp") or 0) < now:
            return None
        user_type = str(payload.get("usertype") or "").casefold()
        allow_non_admin = bool(
            getattr(self.settings, "brainid_oidc_allow_non_admin_sessions", False)
        )
        if user_type != "admin" and not (allow_non_admin and user_type):
            return None
        if self._is_session_revoked(payload, now):
            return None
        return payload


__all__ = ["BrainIdOidcService", "SESSION_COOKIE_NAME"]
