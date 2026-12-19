"""Per provider/model circuit breaker (closed -> open -> half-open probe)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class CircuitState:
    state: str = "closed"
    failure_count: int = 0
    success_count: int = 0
    opened_at: float | None = None
    last_failure_at: float | None = None
    last_success_at: float | None = None
    last_failure_reason: str | None = None


class CircuitBreaker:
    def __init__(
        self,
        *,
        enabled: bool = False,
        failure_threshold: int = 3,
        cooldown_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
        on_open: Callable[[str, dict[str, Any]], None] | None = None,
        on_close: Callable[[str], None] | None = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.failure_threshold = max(1, int(failure_threshold or 3))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds or 0.0))
        self._clock = clock or time.monotonic
        self._states: dict[str, CircuitState] = {}
        self._lock = threading.Lock()
        self.on_open = on_open
        self.on_close = on_close

    @staticmethod
    def make_key(provider: str, model: str | None = None) -> str:
        text = (provider or "").strip()
        if model:
            return f"{text}:{str(model).strip()}"
        return text

    def _now(self) -> float:
        return float(self._clock())

    def _refresh(self, entry: CircuitState, now: float) -> None:
        if (
            entry.state == "open"
            and entry.opened_at is not None
            and now - entry.opened_at >= self.cooldown_seconds
        ):
            entry.state = "half_open"

    def allow(self, key: str) -> tuple[bool, str]:
        """Whether one call is allowed now; transitions open -> half_open."""

        if not self.enabled:
            return True, "closed"
        with self._lock:
            entry = self._states.setdefault(key, CircuitState())
            now = self._now()
            self._refresh(entry, now)
            if entry.state == "open":
                return False, "open"
            if entry.state == "half_open":
                return True, "half_open"
            return True, "closed"

    def record_success(self, key: str) -> None:
        if not self.enabled:
            return
        closed_callback = False
        with self._lock:
            entry = self._states.setdefault(key, CircuitState())
            previous = entry.state
            entry.state = "closed"
            entry.failure_count = 0
            entry.opened_at = None
            entry.success_count += 1
            entry.last_success_at = self._now()
            closed_callback = previous in {"open", "half_open"}
        if closed_callback and self.on_close is not None:
            try:
                self.on_close(key)
            except Exception:
                pass

    def record_failure(self, key: str, reason: str = "provider_failure") -> None:
        if not self.enabled:
            return
        opened_info: dict[str, Any] | None = None
        with self._lock:
            entry = self._states.setdefault(key, CircuitState())
            now = self._now()
            entry.failure_count += 1
            entry.last_failure_at = now
            entry.last_failure_reason = reason[:200]
            if entry.state == "half_open":
                entry.state = "open"
                entry.opened_at = now
                opened_info = self._info(key, entry, reason)
            elif entry.failure_count >= self.failure_threshold:
                entry.state = "open"
                entry.opened_at = now
                opened_info = self._info(key, entry, reason)
        if opened_info is not None and self.on_open is not None:
            try:
                self.on_open(key, opened_info)
            except Exception:
                pass

    def _info(
        self, key: str, entry: CircuitState, reason: str | None = None
    ) -> dict[str, Any]:
        return {
            "key": key,
            "provider": key.split(":", 1)[0],
            "model": key.split(":", 1)[1] if ":" in key else None,
            "failure_count": entry.failure_count,
            "failure_threshold": self.failure_threshold,
            "cooldown_seconds": self.cooldown_seconds,
            "reason": reason or entry.last_failure_reason,
        }

    def state(self, key: str) -> str:
        if not self.enabled:
            return "closed"
        with self._lock:
            entry = self._states.get(key)
            if entry is None:
                return "closed"
            self._refresh(entry, self._now())
            return entry.state

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            circuits: dict[str, dict[str, Any]] = {}
            for key, entry in self._states.items():
                self._refresh(entry, now)
                circuits[key] = {
                    "state": entry.state,
                    "failure_count": entry.failure_count,
                    "success_count": entry.success_count,
                    "opened_at": entry.opened_at,
                    "last_failure_at": entry.last_failure_at,
                    "last_success_at": entry.last_success_at,
                    "last_failure_reason": entry.last_failure_reason,
                    "cooldown_remaining_seconds": (
                        max(0.0, self.cooldown_seconds - (now - entry.opened_at))
                        if entry.state == "open" and entry.opened_at is not None
                        else 0.0
                    ),
                }
        return {
            "enabled": self.enabled,
            "failure_threshold": self.failure_threshold,
            "cooldown_seconds": self.cooldown_seconds,
            "circuits": circuits,
        }

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._states.clear()
            else:
                self._states.pop(key, None)


__all__ = ["CircuitBreaker", "CircuitState"]
