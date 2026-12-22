from __future__ import annotations

from typing import Any


CRITICAL_COMPONENTS = ("database", "object_store", "vector_store")


class ReadinessService:
    """Combine startup degradation state with live dependency probes."""

    def __init__(self, container: Any) -> None:
        self.container = container
        self._failed_probes: set[str] = set()
        self._probe_snapshots: dict[str, tuple[str | None, str | None]] = {}

    def check(self) -> dict[str, Any]:
        statuses = self.container.backend_status.all()
        blockers: set[str] = set()
        components: dict[str, dict[str, Any]] = {}
        database_ok, database_reason = self._probe_database()
        for name in CRITICAL_COMPONENTS:
            status = statuses.get(name)
            previously_failed = name in self._failed_probes
            retained_degraded = bool(getattr(status, "degraded", False)) and not previously_failed
            entry: dict[str, Any] = {
                "requested": getattr(status, "requested", None),
                "effective": getattr(status, "effective", None),
                "degraded": retained_degraded,
                "live": True,
                "reason": getattr(status, "reason", None),
            }
            if retained_degraded:
                blockers.add(name)
            if name == "database":
                ok, reason = database_ok, database_reason
            elif name == "object_store":
                ok, reason = self._probe_object_store()
            else:
                ok, reason = self._probe_vector_store(database_ok)
            if ok:
                if previously_failed:
                    self._failed_probes.discard(name)
                    if not retained_degraded:
                        self._restore(name)
                        entry["effective"] = getattr(status, "requested", None)
                        entry["reason"] = None
                components[name] = entry
                continue
            entry["live"] = False
            entry["live_reason"] = reason
            entry["degraded"] = True
            blockers.add(name)
            if name not in self._failed_probes:
                self._probe_snapshots[name] = (
                    getattr(status, "requested", None),
                    getattr(status, "effective", None),
                )
                self._failed_probes.add(name)
            self._mark_degraded(name, reason or "probe_failed")
            components[name] = entry
        return {
            "status": "not_ready" if blockers else "ready",
            "service": "heart",
            "blockers": sorted(blockers),
            "components": components,
        }

    def _probe_database(self) -> tuple[bool, str | None]:
        try:
            row = self.container.db.fetchone("SELECT 1 AS ok") or {}
            if int(row.get("ok") or 0) != 1:
                return False, "database_probe_invalid"
            return True, None
        except Exception as exc:
            return False, f"database_probe_failed:{type(exc).__name__}"

    def _probe_object_store(self) -> tuple[bool, str | None]:
        store = self.container.object_store
        try:
            healthcheck = getattr(store, "healthcheck", None)
            if callable(healthcheck):
                if healthcheck() is False:
                    return False, "object_store_probe_failed"
                return True, None
            store.exists("local://__heart_readiness_probe__.none")
            return True, None
        except Exception as exc:
            reason = getattr(exc, "reason", None)
            return False, f"object_store_probe_failed:{reason or type(exc).__name__}"

    def _probe_vector_store(self, database_ok: bool) -> tuple[bool, str | None]:
        store = self.container.vector_store
        probe = getattr(store, "probe", None)
        if callable(probe):
            try:
                if probe() is False:
                    return False, "vector_store_probe_failed"
                return True, None
            except Exception as exc:
                return False, f"vector_store_probe_failed:{type(exc).__name__}"
        healthcheck = getattr(store, "healthcheck", None)
        if callable(healthcheck):
            try:
                if healthcheck() is False:
                    return False, "vector_store_probe_failed"
                return True, None
            except Exception as exc:
                return False, f"vector_store_probe_failed:{type(exc).__name__}"
        if not database_ok:
            return False, "vector_store_database_unavailable"
        return True, None

    def _restore(self, name: str) -> None:
        requested, effective = self._probe_snapshots.pop(name, (None, None))
        self.container.backend_status.register(
            name,
            requested=str(requested or "unknown"),
            effective=str(effective or requested or "available"),
            degraded=False,
            reason=None,
        )
    def _mark_degraded(self, name: str, reason: str) -> None:
        tracker = self.container.backend_status
        current = tracker.get(name)
        if current is None or not current.degraded:
            tracker.degrade(
                name,
                requested=getattr(current, "requested", None),
                effective="unavailable",
                reason=reason,
            )


__all__ = ["ReadinessService"]
