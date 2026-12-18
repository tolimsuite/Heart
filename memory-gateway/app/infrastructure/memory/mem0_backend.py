from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from app.domain.ids import new_id
from app.domain.models.memory import MemoryItem, MemorySearchHit
from app.domain.ports import MemoryBackend, VectorStore
from app.infrastructure.memory.backends import LocalMemoryBackend
from app.infrastructure.persistence.memory_store import MemoryStore
from app.infrastructure.status import safe_reason


class Mem0Unavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Mem0Backend(MemoryBackend):
    """Mem0-shaped memory backend with a local metadata/vector mirror.

    Mem0 is used for memory-management endpoints (add/update/delete). The
    authoritative metadata lives in MemoryStore and all vector reads/writes go
    through the shared VectorStore (pgvector in V2), never through Mem0's
    internal vector index. This keeps a single recall path in MemoryService.
    """

    sync_on_write = True

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        store: MemoryStore | None = None,
        vector_store: VectorStore | None = None,
        fallback: MemoryBackend | None = None,
        client: Any | None = None,
        timeout_ms: int = 5_000,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key
        self.store = store
        self.vector_store = vector_store
        self.fallback = fallback or (
            LocalMemoryBackend(store, vector_store)
            if store is not None and vector_store is not None
            else None
        )
        self.client = client
        self.timeout_ms = max(100, int(timeout_ms or 5_000))
        self.on_degrade = on_degrade
        self._degraded = not self.configured
        self._degradation_reason = (
            None if self.configured else "missing_credentials:mem0"
        )

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def degradation_reason(self) -> str | None:
        return self._degradation_reason

    @property
    def effective_backend(self) -> str:
        return "local" if self._degraded else "mem0"

    def _mark_degraded(self, reason: str) -> None:
        self._degraded = True
        self._degradation_reason = reason[:200]
        if self.on_degrade is not None:
            try:
                self.on_degrade(self._degradation_reason)
            except Exception:
                pass

    def _mark_healthy(self) -> None:
        self._degraded = False
        self._degradation_reason = None

    def _local(self) -> MemoryBackend:
        if self.fallback is not None:
            return self.fallback
        if self.store is not None and self.vector_store is not None:
            self.fallback = LocalMemoryBackend(self.store, self.vector_store)
            return self.fallback
        raise Mem0Unavailable("local_memory_backend_not_configured")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.configured:
            raise Mem0Unavailable("missing_credentials:mem0")
        headers = {
            "Authorization": f"Token {self.api_key}",
            "Content-Type": "application/json",
        }
        owns_client = self.client is None
        client = self.client or httpx.Client(timeout=self.timeout_ms / 1000.0)
        try:
            suffix = path
            if self.base_url.endswith("/v1") and suffix.startswith("/v1/"):
                suffix = suffix[3:]
            url = f"{self.base_url}{suffix}"
            request = getattr(client, "request", None)
            if callable(request):
                response = request(
                    method,
                    url,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout_ms / 1000.0,
                )
            else:
                response = getattr(client, method.lower())(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=self.timeout_ms / 1000.0,
                )
        finally:
            if owns_client:
                client.close()
        if int(getattr(response, "status_code", 0) or 0) >= 400:
            raise Mem0Unavailable(
                f"mem0_http_status:{int(getattr(response, 'status_code', 0) or 0)}"
            )
        try:
            body = response.json()
        except Exception:
            return {}
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _metadata(memory: MemoryItem) -> dict[str, Any]:
        return {
            **dict(memory.metadata),
            "memory_id": memory.id,
            "tenant_id": memory.tenant_id,
            "user_id": memory.user_id,
            "project_id": memory.project_id,
            "canvas_id": memory.canvas_id,
            "memory_type": memory.memory_type,
            "status": memory.status,
            "vector_store": "external",
        }

    def add(self, memory: MemoryItem | dict[str, Any]) -> MemoryItem:
        if isinstance(memory, MemoryItem):
            item = memory
        else:
            data = dict(memory)
            data.setdefault("id", new_id("mem"))
            item = MemoryItem.model_validate(data)
        local = self._local()
        if self.configured:
            try:
                self._request(
                    "POST",
                    "/v1/memories/",
                    {
                        "messages": [{"role": "user", "content": item.content}],
                        "user_id": item.user_id,
                        "metadata": self._metadata(item),
                    },
                )
                self._mark_healthy()
            except Exception as exc:
                self._mark_degraded(safe_reason(exc, "mem0_add_failed"))
        else:
            self._mark_degraded("missing_credentials:mem0")
        return local.add(item)

    def search(
        self, query: str, filters: dict[str, Any] | None, top_k: int
    ) -> list[MemorySearchHit]:
        if not self.configured:
            self._mark_degraded("missing_credentials:mem0")
        return self._local().search(query, filters, top_k)

    def get(self, memory_id: str) -> MemoryItem | None:
        if not self.configured:
            self._mark_degraded("missing_credentials:mem0")
        return self._local().get(memory_id)

    def update(self, memory_id: str, content: str, **fields: Any) -> MemoryItem:
        local = self._local()
        if self.configured:
            try:
                self._request(
                    "PATCH",
                    f"/v1/memories/{memory_id}/",
                    {"text": content, "metadata": fields},
                )
                self._mark_healthy()
            except Exception as exc:
                self._mark_degraded(safe_reason(exc, "mem0_update_failed"))
        else:
            self._mark_degraded("missing_credentials:mem0")
        return local.update(memory_id, content, **fields)

    def delete(self, memory_id: str) -> MemoryItem:
        local = self._local()
        if self.configured:
            try:
                self._request("DELETE", f"/v1/memories/{memory_id}/")
                self._mark_healthy()
            except Exception as exc:
                self._mark_degraded(safe_reason(exc, "mem0_delete_failed"))
        else:
            self._mark_degraded("missing_credentials:mem0")
        return local.delete(memory_id)

    def healthcheck(self) -> dict[str, Any]:
        started = time.perf_counter()
        if not self.configured:
            raise Mem0Unavailable("missing_credentials:mem0")
        self._request("GET", "/v1/memories/", None)
        self._mark_healthy()
        return {
            "backend": "mem0",
            "status": "healthy",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


__all__ = ["Mem0Backend", "Mem0Unavailable"]
