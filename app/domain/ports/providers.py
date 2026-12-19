from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from app.domain.models.provider import ProviderRequest, ProviderResponse


class ProviderAdapter(ABC):
    provider_name: str
    capabilities: dict[str, Any] = {}
    quota: dict[str, Any] = {}
    timeout_ms: int = 30_000
    retry_policy: dict[str, Any] = {
        "max_attempts": 1,
        "backoff_ms": 0,
    }
    health: str = "healthy"
    configured: bool = True

    def descriptor(self) -> dict[str, Any]:
        return {
            "name": self.provider_name,
            "capabilities": dict(self.capabilities),
            "quota": dict(self.quota),
            "timeout_ms": int(self.timeout_ms),
            "retry_policy": dict(self.retry_policy),
            "health": self.health,
            "configured": bool(self.configured),
        }

    @abstractmethod
    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        raise NotImplementedError


class ProviderResolverPort(Protocol):
    def get(self, name: str) -> ProviderAdapter: ...

    def describe(self, name: str) -> dict[str, Any]: ...

    def list_descriptors(self) -> list[dict[str, Any]]: ...

    def health(self, name: str) -> dict[str, Any]: ...
