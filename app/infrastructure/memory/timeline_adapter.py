"""Lazy, optional Graphiti-style timeline adapter (V3-1).

The local field implementation (valid_time / transaction_time /
superseded_by) is always authoritative. GraphitiTimelineAdapter only mirrors
supersede/invalidation events to an optional external timeline when
GRAPHITI_ENDPOINT and GRAPHITI_API_KEY are configured; any missing
configuration, missing dependency or runtime failure marks the adapter
degraded and keeps the local fields working. Nothing external is imported at
module import time or contacted on the default local/mock path.
"""

from __future__ import annotations

import importlib.util
from typing import Any, Callable

from app.core.config.settings import Settings
from app.domain.ids import iso_now
from app.domain.models.memory import MemoryItem
from app.domain.policies.timeline import apply_supersede
from app.domain.ports.timeline import TimelinePort
from app.infrastructure.status import DegradationTracker, safe_reason

GRAPHITI_MODULES: tuple[str, ...] = ("graphiti_core", "graphiti")


def has_graphiti_dependency() -> bool:
    """Check the optional Graphiti package without importing it."""

    for name in GRAPHITI_MODULES:
        try:
            if importlib.util.find_spec(name) is not None:
                return True
        except (ImportError, ValueError):
            continue
    return False


class LocalTimelineAdapter(TimelinePort):
    """Local fallback: records temporal fields and lineage in the store."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.requested_backend = "local"
        self.effective_backend = "local"
        self.degraded = False
        self.degradation_reason: str | None = None

    def status(self) -> dict[str, Any]:
        return {
            "requested_backend": self.requested_backend,
            "backend": self.effective_backend,
            "effective_backend": self.effective_backend,
            "degraded": bool(self.degraded),
            "degradation_reason": self.degradation_reason,
        }

    def supersede(
        self,
        old: MemoryItem,
        new: MemoryItem,
        *,
        reason: str = "new_fact",
        conflict: bool = False,
    ) -> MemoryItem:
        return apply_supersede(
            self.store, old, new, reason=reason, conflict=conflict
        )

    def invalidate(
        self,
        memory: MemoryItem,
        *,
        reason: str,
        effective_at: str | None = None,
        status: str = "decayed",
    ) -> MemoryItem:
        timestamp = effective_at or iso_now()
        metadata = dict(memory.metadata or {})
        timeline_meta = metadata.get("timeline")
        timeline_meta = (
            dict(timeline_meta) if isinstance(timeline_meta, dict) else {}
        )
        timeline_meta.update(
            {
                "invalidated_at": timestamp,
                "invalidate_reason": reason,
                "previous_status": memory.status,
            }
        )
        metadata["timeline"] = timeline_meta
        metadata.setdefault("valid_until", timestamp)
        return self.store.update(
            memory.id,
            status=status,
            metadata=metadata,
            transaction_time=timestamp,
        )


class GraphitiTimelineAdapter(LocalTimelineAdapter):
    """Optional Graphiti-style HTTP mirror with local-field fallback."""

    def __init__(
        self,
        store: Any,
        *,
        endpoint: str | None = None,
        api_key: str | None = None,
        client: Any | None = None,
        timeout_seconds: float = 2.0,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(store)
        self.requested_backend = "graphiti"
        self.endpoint = (endpoint or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip() or None
        self.client = client
        self.timeout_seconds = max(0.2, float(timeout_seconds or 2.0))
        self.on_degrade = on_degrade
        self._notified = False
        if client is None and (not self.endpoint or not self.api_key):
            self._mark_degraded("missing_credentials:graphiti")
        elif client is None and not has_graphiti_dependency():
            self._mark_degraded("missing_dependency:graphiti_core")
        else:
            self.effective_backend = "graphiti"

    def _mark_degraded(self, reason: str) -> None:
        self.degraded = True
        self.effective_backend = "local"
        self.degradation_reason = reason[:200]
        if self.on_degrade is not None and not self._notified:
            self._notified = True
            try:
                self.on_degrade(self.degradation_reason)
            except Exception:
                pass

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _forward(self, event: str, payload: dict[str, Any]) -> bool:
        if self.degraded:
            return False
        body = {"event": event, **payload}
        try:
            if self.client is not None:
                request = getattr(self.client, "request", None)
                url = self.endpoint or "http://graphiti.local/timeline"
                if callable(request):
                    response = request(
                        "POST",
                        url,
                        json=body,
                        headers=self._headers(),
                        timeout=self.timeout_seconds,
                    )
                else:
                    post = getattr(self.client, "post", None)
                    if not callable(post):
                        raise TypeError("graphiti_client_missing_post")
                    response = post(
                        url,
                        json=body,
                        headers=self._headers(),
                        timeout=self.timeout_seconds,
                    )
            else:
                import httpx  # lazy, optional external call

                with httpx.Client(timeout=self.timeout_seconds) as http:
                    response = http.post(
                        self.endpoint, json=body, headers=self._headers()
                    )
            status_code = int(getattr(response, "status_code", 200) or 0)
            if status_code >= 400:
                raise RuntimeError(f"graphiti_http_status:{status_code}")
            return True
        except Exception as exc:
            self._mark_degraded(safe_reason(exc, "graphiti_unavailable"))
            return False

    def supersede(
        self,
        old: MemoryItem,
        new: MemoryItem,
        *,
        reason: str = "new_fact",
        conflict: bool = False,
    ) -> MemoryItem:
        updated = super().supersede(
            old, new, reason=reason, conflict=conflict
        )
        self._forward(
            "memory.supersede",
            {
                "tenant_id": old.tenant_id,
                "old_memory_id": old.id,
                "new_memory_id": new.id,
                "reason": reason,
                "conflict": bool(conflict),
                "valid_time": new.valid_time,
                "transaction_time": new.transaction_time,
            },
        )
        return updated

    def invalidate(
        self,
        memory: MemoryItem,
        *,
        reason: str,
        effective_at: str | None = None,
        status: str = "decayed",
    ) -> MemoryItem:
        updated = super().invalidate(
            memory,
            reason=reason,
            effective_at=effective_at,
            status=status,
        )
        self._forward(
            "memory.invalidate",
            {
                "tenant_id": memory.tenant_id,
                "memory_id": memory.id,
                "reason": reason,
                "status": status,
                "effective_at": effective_at,
            },
        )
        return updated


def build_timeline_adapter(
    settings: Settings,
    store: Any,
    tracker: DegradationTracker | None = None,
) -> TimelinePort:
    requested = (settings.memory_timeline_backend or "mock").strip().casefold()
    requested = requested or "mock"
    if requested in {"mock", "local"}:
        adapter = LocalTimelineAdapter(store)
        adapter.requested_backend = requested
        if tracker is not None:
            tracker.register(
                "memory_timeline", requested=requested, effective="local"
            )
        return adapter
    if requested == "graphiti":
        def _on_degrade(reason: str) -> None:
            if tracker is not None:
                tracker.degrade(
                    "memory_timeline",
                    requested="graphiti",
                    effective="local",
                    reason=reason,
                )

        adapter = GraphitiTimelineAdapter(
            store,
            endpoint=settings.graphiti_endpoint,
            api_key=settings.graphiti_api_key,
            timeout_seconds=min(
                float(settings.db_connect_timeout_seconds or 2), 2.0
            ),
            on_degrade=_on_degrade,
        )
        if tracker is not None:
            tracker.register(
                "memory_timeline",
                requested="graphiti",
                effective=adapter.effective_backend,
                degraded=adapter.degraded,
                reason=adapter.degradation_reason,
            )
        return adapter
    adapter = LocalTimelineAdapter(store)
    adapter.requested_backend = requested
    adapter.degraded = True
    adapter.degradation_reason = (
        f"unsupported_memory_timeline_backend:{requested}"
    )
    if tracker is not None:
        tracker.register(
            "memory_timeline",
            requested=requested,
            effective="local",
            degraded=True,
            reason=adapter.degradation_reason,
        )
    return adapter


__all__ = [
    "GraphitiTimelineAdapter",
    "LocalTimelineAdapter",
    "build_timeline_adapter",
    "has_graphiti_dependency",
]
