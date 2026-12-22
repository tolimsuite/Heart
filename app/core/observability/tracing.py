from __future__ import annotations

"""Minimal dependency-free W3C Trace Context propagation for Heart."""

import hashlib
import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})(?:-.*)?$")
_traceparent: ContextVar[str | None] = ContextVar("heart_w3c_traceparent", default=None)
_trace_id: ContextVar[str | None] = ContextVar("heart_w3c_trace_id", default=None)
_tracestate: ContextVar[str | None] = ContextVar("heart_w3c_tracestate", default=None)


def _nonzero_hex(length: int) -> str:
    while True:
        value = secrets.token_hex(length // 2)
        if set(value) != {"0"}:
            return value


def parse_traceparent(value: str | None) -> tuple[str, str, str] | None:
    match = _TRACEPARENT_RE.fullmatch(str(value or "").strip().lower())
    if not match:
        return None
    trace_id, parent_span_id, flags = match.groups()
    if set(trace_id) == {"0"} or set(parent_span_id) == {"0"}:
        return None
    return trace_id, parent_span_id, flags


def format_traceparent(trace_id: str, span_id: str, flags: str = "01") -> str:
    return f"00-{trace_id}-{span_id}-{flags}"


def new_span_id() -> str:
    return _nonzero_hex(16)


def current_traceparent() -> str | None:
    return _traceparent.get()


def current_trace_id() -> str | None:
    return _trace_id.get()


def current_tracestate() -> str | None:
    return _tracestate.get()


def outgoing_traceparent() -> str | None:
    parsed = parse_traceparent(_traceparent.get())
    if parsed is None:
        return None
    trace_id, _parent_span, flags = parsed
    return format_traceparent(trace_id, new_span_id(), flags)


def outgoing_trace_headers() -> dict[str, str]:
    parent = outgoing_traceparent()
    if not parent:
        return {}
    headers = {"traceparent": parent}
    state = _tracestate.get()
    if state:
        headers["tracestate"] = state
    return headers


def _trace_id_for(trace_id: str) -> str:
    text = str(trace_id or "").strip()
    if re.fullmatch(r"[0-9a-f]{32}", text) and set(text) != {"0"}:
        return text
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@contextmanager
def bind_trace_context(trace_id: str, *, span_id: str | None = None) -> Iterator[None]:
    """Bind a W3C parent for worker code that only has a stable task trace id."""

    if parse_traceparent(_traceparent.get()) is not None:
        yield
        return
    normalized = _trace_id_for(trace_id)
    parent = format_traceparent(normalized, span_id or new_span_id(), "01")
    token_parent = _traceparent.set(parent)
    token_trace = _trace_id.set(normalized)
    try:
        yield
    finally:
        _trace_id.reset(token_trace)
        _traceparent.reset(token_parent)


class TraceContextMiddleware:
    """Accept/generate W3C trace context and return the server span header."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        parsed = parse_traceparent(
            headers.get(b"traceparent", b"").decode("latin-1", "ignore")
        )
        if parsed is None:
            trace_id = _nonzero_hex(32)
            flags = "01"
        else:
            trace_id, _parent, flags = parsed
        server_span = new_span_id()
        traceparent = format_traceparent(trace_id, server_span, flags)
        state = headers.get(b"tracestate", b"").decode("latin-1", "ignore").strip()[:512] or None
        token_parent = _traceparent.set(traceparent)
        token_trace = _trace_id.set(trace_id)
        token_state = _tracestate.set(state)

        async def send_with_trace(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                response_headers = list(message.get("headers") or [])
                names = {key.lower() for key, _ in response_headers}
                if b"traceparent" not in names:
                    response_headers.append((b"traceparent", traceparent.encode("latin-1")))
                if b"x-trace-id" not in names:
                    response_headers.append((b"x-trace-id", trace_id.encode("latin-1")))
                message = {**message, "headers": response_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            _tracestate.reset(token_state)
            _trace_id.reset(token_trace)
            _traceparent.reset(token_parent)


__all__ = [
    "TraceContextMiddleware",
    "bind_trace_context",
    "current_trace_id",
    "current_traceparent",
    "format_traceparent",
    "new_span_id",
    "outgoing_trace_headers",
    "outgoing_traceparent",
    "parse_traceparent",
]
