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
        state_db: Any = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.failure_threshold = max(1, int(failure_threshold or 3))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds or 0.0))
        # Persisted timestamps must use wall time because another worker may
        # have written them; monotonic time is only valid within one process.
        self._state_db = state_db
        self._clock = clock or (time.time if state_db is not None else time.monotonic)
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

    def _load(self, key: str) -> CircuitState:
        if self._state_db is None:
            return self._states.setdefault(key, CircuitState())
        row = self._state_db.fetchone(
            "SELECT state, failure_count, success_count, opened_at, last_failure_at, "
            "last_success_at, last_failure_reason FROM circuit_breaker_state "
            "WHERE breaker_key = ?",
            (key,),
        )
        if not row:
            return CircuitState()
        def _optional_float(value: Any) -> float | None:
            return None if value is None else float(value)
        return CircuitState(
            state=str(row.get("state") or "closed"),
            failure_count=int(row.get("failure_count") or 0),
            success_count=int(row.get("success_count") or 0),
            opened_at=_optional_float(row.get("opened_at")),
            last_failure_at=_optional_float(row.get("last_failure_at")),
            last_success_at=_optional_float(row.get("last_success_at")),
            last_failure_reason=row.get("last_failure_reason"),
        )

    def _save(self, key: str, entry: CircuitState) -> None:
        if self._state_db is None:
            return
        from app.domain.ids import iso_now

        exists = self._state_db.fetchone(
            "SELECT breaker_key FROM circuit_breaker_state WHERE breaker_key = ?",
            (key,),
        )
        values = (
            entry.state,
            entry.failure_count,
            entry.success_count,
            entry.opened_at,
            entry.last_failure_at,
            entry.last_success_at,
            entry.last_failure_reason,
            iso_now(),
        )
        if exists:
            self._state_db.execute(
                "UPDATE circuit_breaker_state SET state = ?, failure_count = ?, success_count = ?, "
                "opened_at = ?, last_failure_at = ?, last_success_at = ?, last_failure_reason = ?, "
                "updated_at = ? WHERE breaker_key = ?",
                (*values, key),
            )
        else:
            self._state_db.execute(
                "INSERT INTO circuit_breaker_state (state, failure_count, success_count, opened_at, "
                "last_failure_at, last_success_at, last_failure_reason, updated_at, breaker_key) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*values, key),
            )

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
            entry = self._load(key)
            now = self._now()
            before = entry.state
            self._refresh(entry, now)
            if entry.state != before:
                self._save(key, entry)
            if self._state_db is None:
                self._states[key] = entry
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
            entry = self._load(key)
            previous = entry.state
            entry.state = "closed"
            entry.failure_count = 0
            entry.opened_at = None
            entry.success_count += 1
            entry.last_success_at = self._now()
            if self._state_db is None:
                self._states[key] = entry
            self._save(key, entry)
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
            entry = self._load(key)
            now = self._now()
            entry.failure_count += 1
            entry.last_failure_at = now
            entry.last_failure_reason = reason[:200]
            if entry.state == "half_open":
                entry.state = "open"
                entry.opened_at = now
                opened_info = self._info(key, entry, reason)
            elif entry.state == "closed" and entry.failure_count >= self.failure_threshold:
                entry.state = "open"
                entry.opened_at = now
                opened_info = self._info(key, entry, reason)
            if self._state_db is None:
                self._states[key] = entry
            self._save(key, entry)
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
            entry = self._load(key)
            before = entry.state
            self._refresh(entry, self._now())
            if entry.state != before:
                self._save(key, entry)
            if self._state_db is None:
                self._states[key] = entry
            return entry.state

    def _snapshot_entry(self, entry: CircuitState, now: float) -> dict[str, Any]:
        return {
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

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            circuits: dict[str, dict[str, Any]] = {}
            if self._state_db is None:
                items = [(key, entry) for key, entry in self._states.items()]
            else:
                rows = self._state_db.fetchall(
                    "SELECT breaker_key FROM circuit_breaker_state ORDER BY breaker_key"
                )
                items = [(str(row["breaker_key"]), self._load(str(row["breaker_key"]))) for row in rows]
            for key, entry in items:
                before = entry.state
                self._refresh(entry, now)
                if self._state_db is not None and entry.state != before:
                    self._save(key, entry)
                circuits[key] = self._snapshot_entry(entry, now)
        return {
            "enabled": self.enabled,
            "failure_threshold": self.failure_threshold,
            "cooldown_seconds": self.cooldown_seconds,
            "backend": "database" if self._state_db is not None else "memory",
            "circuits": circuits,
        }

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if self._state_db is not None:
                if key is None:
                    self._state_db.execute("DELETE FROM circuit_breaker_state")
                else:
                    self._state_db.execute(
                        "DELETE FROM circuit_breaker_state WHERE breaker_key = ?", (key,)
                    )
                return
            if key is None:
                self._states.clear()
            else:
                self._states.pop(key, None)


__all__ = ["CircuitBreaker", "CircuitState"]
