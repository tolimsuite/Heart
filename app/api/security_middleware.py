"""ASGI auth: BrainID user sessions, service caller token, and admin config gate."""

from __future__ import annotations

import hmac
import json
from http.cookies import SimpleCookie
from urllib.parse import parse_qsl, urlencode

from fastapi import Request
from fastapi.responses import JSONResponse

from app.capabilities.governance.security.context import (
    RequestIdentity,
    reset_current_identity,
    set_current_identity,
)
from app.core.brainid_oidc import SESSION_COOKIE_NAME

_PROVIDER_CALLBACK_PREFIX = "/api/v1/provider-callbacks/"
_INJECT_PREFIXES = (
    "/api/v1/memory/",
    "/api/v1/quality/reviews",
    "/api/v1/api-keys",
)
_INJECT_EXACT = {
    "/api/v1/generation/tasks",
    "/api/v1/videos",
    "/api/v1/decompose-tasks",
    "/api/v1/eval/offline-runs",
    "/api/v1/calibration/apply",
}


# Configuration/backoffice operations require a BrainID administrator session.
# AI runtime endpoints (generation, memory, videos, tasks, quality, upstream,
# review workflow and model registry reads) are ordinary authenticated use.
_ADMIN_CONFIG_PREFIXES = (
    "/api/v1/admin",
    "/api/v1/compliance",
    "/api/v1/calibration",
    "/api/v1/eval",
    "/api/v1/events",
    "/api/v1/harness",
    "/api/v1/maintenance",
    "/api/v1/policies",
    "/api/v1/providers",
    "/api/v1/quota",
    "/api/v1/storage",
    "/api/v1/webhooks",
)


def _is_admin_config_path(path: str) -> bool:
    if path == "/api/v1/models/registry":
        return False
    return any(path.startswith(prefix) for prefix in _ADMIN_CONFIG_PREFIXES) or (
        path == "/api/v1/models" or path.startswith("/api/v1/models/")
    )


def _path_needs_identity_injection(path: str) -> bool:
    return path in _INJECT_EXACT or any(
        path.startswith(prefix) for prefix in _INJECT_PREFIXES
    )


class SecurityContextMiddleware:
    """Authenticate /api/v1; admin usertype is required only for config paths."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not path.startswith("/api/v1"):
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        if method == "POST" and path.startswith(_PROVIDER_CALLBACK_PREFIX):
            await self.app(scope, receive, send)
            return

        container = scope["app"].state.container
        settings = container.settings
        headers = {key.lower(): value for key, value in scope.get("headers", [])}

        def header(name: str) -> str:
            return headers.get(name.lower().encode("latin-1"), b"").decode("latin-1").strip()

        query_pairs = parse_qsl(
            (scope.get("query_string") or b"").decode("latin-1"),
            keep_blank_values=True,
        )
        scope.setdefault("state", {})["original_query_string"] = (
            scope.get("query_string") or b""
        )

        def query_values(name: str) -> list[str]:
            return [
                str(value).strip()
                for key, value in query_pairs
                if key == name and str(value).strip()
            ]

        body_bytes = b""
        body_obj = None
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            request = Request(scope, receive)
            try:
                body_bytes = await request.body()
            except Exception:
                body_bytes = b""
            if body_bytes:
                try:
                    parsed = json.loads(body_bytes)
                    if isinstance(parsed, dict):
                        body_obj = parsed
                except Exception:
                    body_obj = None

        def body_claim(name: str) -> str | None:
            if isinstance(body_obj, dict):
                value = body_obj.get(name)
                if value is not None and str(value).strip():
                    return str(value).strip()
            return None

        tenant_claims: list[str] = []
        user_claims: list[str] = []
        project_claims: list[str] = []
        canvas_claims: list[str] = []
        for values, name in (
            (tenant_claims, "tenant_id"), (user_claims, "user_id"),
            (project_claims, "project_id"), (canvas_claims, "canvas_id"),
        ):
            for value in (
                header(f"X-{name.replace('_', '-')}"),
                *query_values(name),
                body_claim(name),
            ):
                if value and value not in values:
                    values.append(value)

        authorization = header("authorization")
        bearer = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        candidate = header("x-api-key") or bearer
        identity = self._service_identity(settings, candidate)
        if identity is None and candidate:
            claims = container.brainid_oidc.verify_session(candidate)
            if claims is not None:
                identity = self._oidc_identity(settings, claims)
        if identity is None:
            cookie_token = self._session_cookie(header("cookie"))
            claims = container.brainid_oidc.verify_session(cookie_token)
            if claims is not None:
                identity = self._oidc_identity(settings, claims)

        if identity is None:
            if bool(getattr(settings, "auth_enabled", False)):
                await self._deny(send, status_code=401, code="auth_required")
                return
            # Local development may select a data context explicitly. This is
            # not an authorization boundary: every caller is an admin.
            identity = RequestIdentity(
                tenant_id=settings.default_tenant_id,
                user_id=settings.default_user_id,
                role="admin",
                auth_method="local",
                is_default_local=True,
            )

        if _is_admin_config_path(path) and str(identity.role).casefold() != "admin":
            await self._deny(send, status_code=403, code="admin_required")
            return

        auth_method = str(identity.auth_method or "").casefold()
        admin_config_request = _is_admin_config_path(path)
        can_select_context = auth_method in {"service_token", "local"} or (
            auth_method == "brainid_oidc"
            and str(identity.role).casefold() == "admin"
            and admin_config_request
        )
        if not can_select_context:
            mismatched = any(
                claim != str(identity.tenant_id) for claim in tenant_claims
            ) or any(claim != str(identity.user_id) for claim in user_claims)
            if mismatched:
                await self._deny(
                    send,
                    status_code=403,
                    code="identity_scope_forbidden",
                )
                return
        if can_select_context:
            if tenant_claims:
                identity.tenant_id = tenant_claims[0]
            if user_claims:
                identity.user_id = user_claims[0]
            if tenant_claims or user_claims:
                identity.is_default_local = False
        if len(project_claims) == 1:
            identity.project_id = project_claims[0]
        if len(canvas_claims) == 1:
            identity.canvas_id = canvas_claims[0]

        if auth_method == "service_token":
            allowed_raw = str(
                getattr(settings, "service_token_allowed_tenants", "") or ""
            )
            allowed_tenants = {
                item.strip().casefold()
                for item in allowed_raw.split(",")
                if item.strip()
            }
            if allowed_tenants and str(identity.tenant_id).casefold() not in allowed_tenants:
                audit = getattr(container, "audit", None)
                if audit is not None:
                    try:
                        audit.log(
                            "auth.service_tenant_forbidden",
                            tenant_id=str(identity.tenant_id),
                            user_id=str(identity.user_id),
                            trace_id="service-token-scope",
                            resource_type="auth",
                            resource_id=str(identity.user_id),
                            status="denied",
                            detail={"path": path},
                        )
                    except Exception:
                        pass
                await self._deny(
                    send,
                    status_code=403,
                    code="service_tenant_forbidden",
                )
                return

        if bool(getattr(settings, "rate_limit_enabled", False)):
            try:
                state = container.rate_limiter.check(identity.user_id)
            except Exception:
                state = {"allowed": True}
            if not state.get("allowed", True):
                await self._deny(
                    send,
                    status_code=429,
                    code="rate_limited",
                    headers={"Retry-After": str(max(1, int(state.get("retry_after") or 1)))},
                )
                return

        # Apply the resolved local context to request defaults as well, so
        # endpoints taking tenant/user fields still see the selected context.
        if isinstance(body_obj, dict) and _path_needs_identity_injection(path):
            if not body_obj.get("tenant_id"):
                body_obj["tenant_id"] = identity.tenant_id
            if not body_obj.get("user_id") and "user_id" not in body_obj:
                body_obj["user_id"] = identity.user_id
            body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
        new_query = list(query_pairs)
        if not any(key == "tenant_id" for key, _ in query_pairs):
            new_query.append(("tenant_id", identity.tenant_id))
        if not any(key == "user_id" for key, _ in query_pairs):
            new_query.append(("user_id", identity.user_id))
        scope["query_string"] = urlencode(new_query).encode("latin-1")
        if body_obj is not None:
            for index, (name, _) in enumerate(scope.get("headers", [])):
                if name.lower() == b"content-length":
                    scope["headers"][index] = (
                        b"content-length",
                        str(len(body_bytes)).encode("latin-1"),
                    )

        scope.setdefault("state", {})["identity"] = identity
        token = set_current_identity(identity)
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            sent_body = False

            async def replay_receive():
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": body_bytes, "more_body": False}
                return await receive()

            downstream_receive = replay_receive
        else:
            downstream_receive = receive
        try:
            await self.app(scope, downstream_receive, send)
        finally:
            reset_current_identity(token)

    @staticmethod
    def _service_identity(settings, token: str) -> RequestIdentity | None:
        configured = str(getattr(settings, "service_token", None) or "").strip()
        if not token or not configured:
            return None
        try:
            if not hmac.compare_digest(token.encode("utf-8"), configured.encode("utf-8")):
                return None
        except Exception:
            return None
        return RequestIdentity(
            tenant_id=settings.default_tenant_id,
            user_id=settings.default_user_id,
            role="service",
            auth_method="service_token",
            is_default_local=False,
        )

    @staticmethod
    def _oidc_identity(settings, claims: dict) -> RequestIdentity:
        return RequestIdentity(
            tenant_id=settings.default_tenant_id,
            user_id=str(claims.get("sub") or claims.get("username") or "user"),
            role=str(claims.get("usertype") or "user").strip().casefold() or "user",
            auth_method="brainid_oidc",
            is_default_local=False,
        )

    @staticmethod
    def _session_cookie(raw_cookie: str) -> str:
        if not raw_cookie:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw_cookie)
            morsel = jar.get(SESSION_COOKIE_NAME)
            return str(morsel.value).strip() if morsel is not None else ""
        except Exception:
            return ""

    @staticmethod
    async def _deny(send, *, status_code: int, code: str, headers: dict[str, str] | None = None) -> None:
        messages = {
            "auth_required": "a BrainID session or service token is required",
            "admin_required": "BrainID administrator (usertype=admin) is required for this configuration API",
            "identity_scope_forbidden": "the requested tenant or user does not match the authenticated identity",
            "service_tenant_forbidden": "the requested tenant is outside the service token's delegated scope",
            "rate_limited": "rate limit exceeded",
        }
        response = JSONResponse(
            status_code=status_code,
            content={"error": {"code": code, "message": messages.get(code, code), "details": {}}},
            headers=headers or {},
        )
        await response({"type": "http"}, lambda: None, send)


__all__ = ["SecurityContextMiddleware"]
