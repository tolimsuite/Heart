"""V4-1 ASGI security context middleware: identity, RBAC, API keys, rate limit."""

from __future__ import annotations

import hmac
import json
import re
from urllib.parse import parse_qsl, unquote, urlencode

from fastapi import Request
from fastapi.responses import JSONResponse

from app.capabilities.governance.security.context import (
    RequestIdentity,
    reset_current_identity,
    set_current_identity,
)
from app.capabilities.governance.security.rbac import (
    ROLES,
    required_permission,
    role_has_permission,
    scopes_allow,
)
from app.domain.ids import new_id

_TENANT_PATH = re.compile(r"^/api/v1/tenants/([^/]+)/")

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


def _path_needs_identity_injection(path: str) -> bool:
    return path in _INJECT_EXACT or any(
        path.startswith(prefix) for prefix in _INJECT_PREFIXES
    )


class SecurityContextMiddleware:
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
        container = scope["app"].state.container
        settings = container.settings
        method = str(scope.get("method") or "GET").upper()

        request = Request(scope, receive)
        raw_headers = {
            k.lower(): v for k, v in scope.get("headers", [])
        }

        def header(name: str) -> str | None:
            value = raw_headers.get(name.lower().encode("latin-1"))
            if value is None:
                return None
            try:
                return value.decode("latin-1").strip()
            except Exception:
                return None

        query_pairs = parse_qsl(
            (scope.get("query_string") or b"").decode("latin-1"),
            keep_blank_values=True,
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
        for value in (
            header("X-Tenant-Id"),
            *query_values("tenant_id"),
            body_claim("tenant_id"),
        ):
            if value and value not in tenant_claims:
                tenant_claims.append(value)
        for value in (
            header("X-User-Id"),
            *query_values("user_id"),
            body_claim("user_id"),
        ):
            if value and value not in user_claims:
                user_claims.append(value)
        for value in (
            header("X-Project-Id"),
            *query_values("project_id"),
            body_claim("project_id"),
        ):
            if value and value not in project_claims:
                project_claims.append(value)
        for value in (
            header("X-Canvas-Id"),
            *query_values("canvas_id"),
            body_claim("canvas_id"),
        ):
            if value and value not in canvas_claims:
                canvas_claims.append(value)

        path_tenant_match = _TENANT_PATH.match(path)
        path_tenant = (
            unquote(path_tenant_match.group(1))
            if path_tenant_match
            else None
        )
        if path_tenant and path_tenant not in tenant_claims:
            tenant_claims.append(path_tenant)

        # A body may have been parsed before Pydantic defaults; only explicit
        # JSON fields count as claims (prevents default values masking headers).
        raw_api_key = header("X-API-Key")
        auth_header = header("Authorization") or ""
        if not raw_api_key and auth_header.lower().startswith("bearer "):
            raw_api_key = auth_header[7:].strip()
        security_active = bool(
            getattr(settings, "api_key_auth_enabled", False)
            or getattr(settings, "auth_enabled", False)
            or getattr(settings, "rbac_enabled", False)
        )
        # Provider callbacks authenticate with provider HMAC signature (and are
        # idempotent in ProviderCallbackService), not tenant API keys; do not
        # let tenant/auth middleware reject valid provider callbacks.
        callback_exempt = (
            method == "POST"
            and path.startswith("/api/v1/provider-callbacks/")
        )
        configured_service_token = str(
            getattr(settings, "service_token", None) or ""
        ).strip()
        service_authenticated = False
        if raw_api_key and configured_service_token and not callback_exempt:
            try:
                service_authenticated = hmac.compare_digest(
                    raw_api_key.encode("utf-8"),
                    configured_service_token.encode("utf-8"),
                )
            except Exception:
                service_authenticated = False
        api_key_record = None
        if (
            raw_api_key
            and (security_active or configured_service_token)
            and not callback_exempt
            and not service_authenticated
        ):
            try:
                api_key_record = container.api_key_service.authenticate(raw_api_key)
            except Exception:
                api_key_record = None
            if api_key_record is None:
                await self._deny(
                    container,
                    scope,
                    receive,
                    send,
                    status_code=401,
                    code="invalid_api_key",
                    message="invalid or revoked API key",
                    audit_action="auth.failed",
                    audit_detail={"reason": "invalid_api_key"},
                    tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                    user_id=(user_claims[0] if user_claims else settings.default_user_id),
                )
                return
        bootstrap_api_key = False
        if (
            bool(getattr(settings, "api_key_auth_enabled", False))
            and api_key_record is None
            and method == "POST"
            and path == "/api/v1/api-keys"
        ):
            try:
                existing_keys = container.db.fetchone(
                    "SELECT COUNT(*) AS n FROM api_key"
                ) or {}
                bootstrap_api_key = int(existing_keys.get("n") or 0) == 0
            except Exception:
                bootstrap_api_key = False
        if (
            bool(getattr(settings, "api_key_auth_enabled", False))
            and api_key_record is None
            and not service_authenticated
            and not bootstrap_api_key
            and not callback_exempt
        ):
            await self._deny(
                container,
                scope,
                receive,
                send,
                status_code=401,
                code="missing_api_key",
                message="API key authentication is required",
                audit_action="auth.failed",
                audit_detail={"reason": "missing_api_key"},
                tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                user_id=(user_claims[0] if user_claims else settings.default_user_id),
            )
            return

        # Conflicting explicit identity claims are rejected (never silently overwritten).
        if not callback_exempt and len(tenant_claims) > 1:
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="tenant_conflict",
                message="conflicting tenant identity claims",
                audit_action="auth.failed",
                audit_detail={"reason": "tenant_conflict"},
                tenant_id=tenant_claims[0], user_id=(user_claims[0] if user_claims else "unknown"),
            )
            return
        if not callback_exempt and len(user_claims) > 1:
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="user_conflict",
                message="conflicting user identity claims",
                audit_action="auth.failed",
                audit_detail={"reason": "user_conflict"},
                tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                user_id=user_claims[0],
            )
            return
        if not callback_exempt and len(project_claims) > 1:
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="project_conflict",
                message="conflicting project visibility claims",
                audit_action="auth.failed",
                audit_detail={"reason": "project_conflict"},
                tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                user_id=(user_claims[0] if user_claims else settings.default_user_id),
            )
            return
        if not callback_exempt and len(canvas_claims) > 1:
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="canvas_conflict",
                message="conflicting canvas visibility claims",
                audit_action="auth.failed",
                audit_detail={"reason": "canvas_conflict"},
                tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                user_id=(user_claims[0] if user_claims else settings.default_user_id),
            )
            return
        if api_key_record is not None:
            bound_tenant = str(api_key_record.get("tenant_id") or "")
            bound_user = str(api_key_record.get("user_id") or "")
            if tenant_claims and tenant_claims[0] != bound_tenant:
                await self._deny(
                    container, scope, receive, send,
                    status_code=403, code="tenant_conflict",
                    message="identity does not match API key binding",
                    audit_action="auth.failed",
                    audit_detail={"reason": "api_key_tenant_conflict"},
                    tenant_id=bound_tenant, user_id=bound_user,
                )
                return
            if user_claims and user_claims[0] != bound_user:
                await self._deny(
                    container, scope, receive, send,
                    status_code=403, code="user_conflict",
                    message="identity does not match API key binding",
                    audit_action="auth.failed",
                    audit_detail={"reason": "api_key_user_conflict"},
                    tenant_id=bound_tenant, user_id=bound_user,
                )
                return
            identity = RequestIdentity(
                tenant_id=bound_tenant,
                user_id=bound_user,
                role=str(api_key_record.get("role") or "viewer"),
                scopes=tuple(api_key_record.get("scopes") or []),
                auth_method="api_key",
                api_key_id=str(api_key_record.get("id") or ""),
                project_id=(project_claims[0] if len(project_claims) == 1 else None),
                canvas_id=(canvas_claims[0] if len(canvas_claims) == 1 else None),
            )
        elif service_authenticated:
            raw_service_scopes = header("X-Scopes") or ""
            service_scopes = tuple(
                item.strip()
                for item in raw_service_scopes.split(",")
                if item.strip()
            )
            identity = RequestIdentity(
                tenant_id=(
                    tenant_claims[0]
                    if tenant_claims
                    else settings.default_tenant_id
                ),
                user_id=(
                    user_claims[0] if user_claims else settings.default_user_id
                ),
                role="admin",
                scopes=service_scopes,
                auth_method="service_token",
                api_key_id="",
                project_id=(project_claims[0] if len(project_claims) == 1 else None),
                canvas_id=(canvas_claims[0] if len(canvas_claims) == 1 else None),
            )
        else:
            if bool(getattr(settings, "auth_enabled", False)) and not callback_exempt:
                if not tenant_claims or not user_claims:
                    await self._deny(
                        container, scope, receive, send,
                        status_code=401, code="missing_identity",
                        message="authentication is required",
                        audit_action="auth.failed",
                        audit_detail={"reason": "missing_identity"},
                        tenant_id=(tenant_claims[0] if tenant_claims else settings.default_tenant_id),
                        user_id=(user_claims[0] if user_claims else settings.default_user_id),
                    )
                    return
            tenant_id = (
                tenant_claims[0] if tenant_claims else settings.default_tenant_id
            )
            user_id = user_claims[0] if user_claims else settings.default_user_id
            role_header = (header("X-Role") or "").strip().casefold()
            if callback_exempt:
                role = "provider_callback"
            elif bootstrap_api_key:
                role = "admin"
            elif role_header in ROLES:
                role = role_header
            elif bool(getattr(settings, "rbac_enabled", False)):
                role = "viewer"
            else:
                role = "admin"
            raw_scopes = header("X-Scopes") or ""
            scopes = tuple(
                item.strip()
                for item in raw_scopes.split(",")
                if item.strip()
            )
            identity = RequestIdentity(
                tenant_id=tenant_id,
                user_id=user_id,
                role=role,
                scopes=scopes,
                auth_method="header_local"
                if getattr(settings, "auth_enabled", False)
                else "local",
                project_id=(project_claims[0] if len(project_claims) == 1 else None),
                canvas_id=(canvas_claims[0] if len(canvas_claims) == 1 else None),
                is_default_local=not (tenant_claims or user_claims),
            )

        if not callback_exempt and path_tenant and path_tenant != identity.tenant_id:
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="tenant_forbidden",
                message="tenant path does not match request tenant",
                audit_action="rbac.denied",
                audit_detail={"reason": "tenant_path_mismatch", "path": path},
                tenant_id=identity.tenant_id, user_id=identity.user_id,
            )
            return

        permission = required_permission(method, path)
        if bool(getattr(settings, "rbac_enabled", False)) and not callback_exempt:
            if not role_has_permission(identity.role, permission):
                await self._deny(
                    container, scope, receive, send,
                    status_code=403, code="forbidden",
                    message="role is not permitted for this operation",
                    audit_action="rbac.denied",
                    audit_detail={
                        "reason": "role_missing_permission",
                        "role": identity.role,
                        "method": method,
                        "path": path,
                        "permission": permission,
                    },
                    tenant_id=identity.tenant_id, user_id=identity.user_id,
                )
                return
        if identity.scopes and not callback_exempt and not scopes_allow(identity.scopes, permission):
            await self._deny(
                container, scope, receive, send,
                status_code=403, code="forbidden",
                message="API key scope does not allow this operation",
                audit_action="rbac.denied",
                audit_detail={
                    "reason": "scope_denied",
                    "method": method,
                    "path": path,
                    "permission": permission,
                },
                tenant_id=identity.tenant_id, user_id=identity.user_id,
            )
            return

        if bool(getattr(settings, "rate_limit_enabled", False)) and not callback_exempt:
            rl_key = f"{identity.tenant_id}:{identity.user_id}"
            try:
                rate_state = container.rate_limiter.check(rl_key)
            except Exception:
                rate_state = {"allowed": True, "retry_after": 0, "limit": 0, "remaining": 0, "backend": "memory"}
            if not rate_state.get("allowed", True):
                retry_after = max(1, int(rate_state.get("retry_after") or 1))
                await self._deny(
                    container, scope, receive, send,
                    status_code=429, code="rate_limited",
                    message="rate limit exceeded",
                    headers={"Retry-After": str(retry_after)},
                    audit_action="rate_limit.exceeded",
                    audit_detail={
                        "tenant_id": identity.tenant_id,
                        "user_id": identity.user_id,
                        "method": method,
                        "path": path,
                        "retry_after": retry_after,
                        "limit": rate_state.get("limit"),
                        "backend": rate_state.get("backend"),
                    },
                    tenant_id=identity.tenant_id, user_id=identity.user_id,
                )
                return
            if container.metrics is not None:
                try:
                    container.metrics.incr("rate_limit.allowed")
                except Exception:
                    pass

        # Inject resolved identity into known JSON request shapes when the
        # client omitted the field (Pydantic defaults would otherwise be demo).
        if isinstance(body_obj, dict) and _path_needs_identity_injection(path):
            if not body_obj.get("tenant_id"):
                body_obj["tenant_id"] = identity.tenant_id
            if not body_obj.get("user_id") and "user_id" not in body_obj:
                body_obj["user_id"] = identity.user_id
            body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")

        # Ensure GET/query endpoints see the resolved tenant/user even when
        # the caller used headers or an API key instead of query parameters.
        existing_tenant_query = any(key == "tenant_id" for key, _ in query_pairs)
        existing_user_query = any(key == "user_id" for key, _ in query_pairs)
        new_query = list(query_pairs)
        if not existing_tenant_query:
            new_query.append(("tenant_id", identity.tenant_id))
        if not existing_user_query:
            new_query.append(("user_id", identity.user_id))
        scope["query_string"] = urlencode(new_query).encode("latin-1")

        if body_obj is not None:
            for index, (name, value) in enumerate(scope.get("headers", [])):
                if name.lower() == b"content-length":
                    scope["headers"][index] = (
                        b"content-length",
                        str(len(body_bytes)).encode("latin-1"),
                    )

        # state + contextvar for dependencies/endpoints.
        scope.setdefault("state", {})["identity"] = identity
        token = set_current_identity(identity)

        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            sent_body = False

            async def replay_receive():
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {
                        "type": "http.request",
                        "body": body_bytes,
                        "more_body": False,
                    }
                return await receive()

            downstream_receive = replay_receive
        else:
            downstream_receive = receive
        try:
            await self.app(scope, downstream_receive, send)
        finally:
            reset_current_identity(token)

    async def _deny(
        self,
        container,
        scope,
        receive,
        send,
        *,
        status_code: int,
        code: str,
        message: str,
        audit_action: str,
        audit_detail: dict,
        tenant_id: str,
        user_id: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        try:
            container.audit.log(
                audit_action,
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=new_id("trace"),
                resource_type="request",
                resource_id=str(scope.get("path") or ""),
                status="warning",
                detail=audit_detail,
            )
        except Exception:
            pass
        if container.metrics is not None:
            try:
                container.metrics.incr(audit_action.replace(".", "_"))
            except Exception:
                pass
        response = JSONResponse(
            status_code=status_code,
            content={"error": {"code": code, "message": message, "details": {}}},
            headers=headers or {},
        )
        await response(scope, receive, send)


__all__ = ["SecurityContextMiddleware"]
