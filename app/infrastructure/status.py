from __future__ import annotations

from dataclasses import asdict, dataclass
from threading import Lock
from typing import Any, Callable


def fail_closed_backends(settings: Any) -> bool:
    return str(getattr(settings, "profile", "") or "").strip().casefold() in {
        "production",
        "prod",
    }


@dataclass
class BackendStatus:
    component: str
    requested: str
    effective: str
    degraded: bool = False
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class DegradationTracker:
    """Small registry for explicit, secret-free backend degradation state."""

    def __init__(self, metrics: Any | None = None) -> None:
        self._statuses: dict[str, BackendStatus] = {}
        self._lock = Lock()
        self._metrics = metrics

    def register(
        self,
        component: str,
        *,
        requested: str,
        effective: str,
        degraded: bool = False,
        reason: str | None = None,
    ) -> BackendStatus:
        status = BackendStatus(
            component=component,
            requested=requested,
            effective=effective,
            degraded=degraded,
            reason=reason,
        )
        with self._lock:
            previous = self._statuses.get(component)
            self._statuses[component] = status
        if degraded and self._metrics is not None and (
            previous is None or not previous.degraded
        ):
            try:
                self._metrics.record_degradation(component)
            except Exception:
                pass
        return status

    def degrade(
        self,
        component: str,
        *,
        requested: str | None = None,
        effective: str,
        reason: str,
    ) -> BackendStatus:
        with self._lock:
            current = self._statuses.get(component)
        return self.register(
            component,
            requested=requested or (current.requested if current else "unknown"),
            effective=effective,
            degraded=True,
            reason=reason,
        )

    def get(self, component: str) -> BackendStatus | None:
        with self._lock:
            return self._statuses.get(component)

    def all(self) -> dict[str, BackendStatus]:
        with self._lock:
            return dict(self._statuses)

    def degraded(self) -> list[BackendStatus]:
        with self._lock:
            return [status for status in self._statuses.values() if status.degraded]

    def callback(
        self, component: str, *, effective: str = "local"
    ) -> Callable[[str], None]:
        def mark(reason: str) -> None:
            current = self.get(component)
            self.degrade(
                component,
                requested=current.requested if current else "unknown",
                effective=effective,
                reason=reason,
            )

        return mark


def safe_reason(exc: BaseException, default: str = "backend_unavailable") -> str:
    """Return a short reason that cannot leak credentials or connection URLs."""

    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason.strip():
        return reason.strip()[:200]
    name = type(exc).__name__.strip()
    return f"{default}:{name}" if name else default


__all__ = ["BackendStatus", "DegradationTracker", "safe_reason"]
