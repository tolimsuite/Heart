from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request


@dataclass
class RequestIdentity:
    tenant_id: str
    user_id: str
    role: str = "admin"
    scopes: tuple[str, ...] = ()
    auth_method: str = "local"
    api_key_id: str | None = None
    project_id: str | None = None
    canvas_id: str | None = None
    is_default_local: bool = False


_current_identity: ContextVar[RequestIdentity | None] = ContextVar(
    "memory_gateway_request_identity", default=None
)


def set_current_identity(identity: RequestIdentity) -> Token:
    return _current_identity.set(identity)


def reset_current_identity(token: Token) -> None:
    try:
        _current_identity.reset(token)
    except Exception:
        pass


def current_identity() -> RequestIdentity | None:
    return _current_identity.get()


def identity_from_request(request: Request | None = None) -> RequestIdentity | None:
    if request is not None:
        state = getattr(request, "state", None)
        identity = getattr(state, "identity", None) if state is not None else None
        if identity is not None:
            return identity
    return current_identity()


__all__ = [
    "RequestIdentity",
    "current_identity",
    "identity_from_request",
    "reset_current_identity",
    "set_current_identity",
]
