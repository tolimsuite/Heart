from __future__ import annotations

import contextlib
import contextvars
import json
import logging
from typing import Any, Iterator

from app.domain.ids import iso_now


_LOGGER_NAME = "memory_gateway.structured"
_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "memory_gateway_trace_id", default=None
)
_logging_configured = False

_SECRET_KEY_FRAGMENTS = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "authorization",
    "credential",
    "access_token",
    "refresh_token",
)


def redact_mapping(value: Any) -> Any:
    """Return a copy of a detail payload with secret-like values masked."""

    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).casefold()
            if any(fragment in normalized for fragment in _SECRET_KEY_FRAGMENTS):
                cleaned[str(key)] = "[REDACTED]"
            else:
                cleaned[str(key)] = redact_mapping(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [redact_mapping(item) for item in value]
    return value


def get_trace_id() -> str | None:
    return _trace_id_var.get()


def set_trace_id(trace_id: str | None) -> contextvars.Token[str | None]:
    return _trace_id_var.set(trace_id or None)


def reset_trace_id(token: contextvars.Token[str | None]) -> None:
    _trace_id_var.reset(token)


@contextlib.contextmanager
def trace_scope(trace_id: str | None) -> Iterator[None]:
    token = set_trace_id(trace_id)
    try:
        yield
    finally:
        reset_trace_id(token)


def configure_structured_logging(level: int | None = None) -> logging.Logger:
    """Attach one JSON-lines handler to the dedicated gateway logger."""

    global _logging_configured
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level if level is not None else logging.INFO)
    logger.propagate = True
    if not _logging_configured:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        _logging_configured = True
    return logger


def log_event(event: str, /, level: str = "info", **fields: Any) -> None:
    """Emit one structured log line carrying the active trace_id."""

    logger = logging.getLogger(_LOGGER_NAME)
    payload: dict[str, Any] = {
        "ts": iso_now(),
        "level": level.upper(),
        "event": event,
        "trace_id": get_trace_id(),
    }
    payload.update(redact_mapping(fields))
    numeric_level = {
        "debug": logging.DEBUG,
        "info": logging.INFO,
        "warning": logging.WARNING,
        "warn": logging.WARNING,
        "error": logging.ERROR,
    }.get(level.casefold(), logging.INFO)
    try:
        message = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        message = json.dumps(
            {"ts": payload["ts"], "event": event, "trace_id": payload["trace_id"]},
            ensure_ascii=False,
        )
    logger.log(
        numeric_level,
        message,
        extra={"trace_id": payload.get("trace_id"), "event": event},
    )


__all__ = [
    "configure_structured_logging",
    "get_trace_id",
    "log_event",
    "redact_mapping",
    "reset_trace_id",
    "set_trace_id",
    "trace_scope",
]
