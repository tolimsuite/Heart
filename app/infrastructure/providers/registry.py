from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.infrastructure.providers.base import ProviderAdapter


class ProviderRegistry:
    def __init__(
        self,
        adapters: ProviderAdapter | Iterable[ProviderAdapter] | Mapping[str, ProviderAdapter] | None = None,
        *extra_adapters: ProviderAdapter,
        **named_adapters: ProviderAdapter,
    ) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        candidates: list[Any] = []
        if adapters is not None:
            if isinstance(adapters, Mapping):
                candidates.extend(adapters.values())
            elif isinstance(adapters, ProviderAdapter):
                candidates.append(adapters)
            elif isinstance(adapters, Iterable):
                candidates.extend(adapters)
            else:
                candidates.append(adapters)
        candidates.extend(extra_adapters)
        candidates.extend(named_adapters.values())
        for adapter in candidates:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        provider_name = getattr(adapter, "provider_name", None)
        if not isinstance(provider_name, str) or not provider_name.strip():
            raise ValueError("provider adapter must define a non-empty provider_name")
        if not callable(getattr(adapter, "invoke", None)):
            raise TypeError("provider adapter must implement invoke()")
        self._adapters[provider_name.strip().casefold()] = adapter

    def find(self, name: str) -> ProviderAdapter | None:
        """Exact lookup without the mock fallback (used by model routing)."""

        return self._adapters.get((name or "").strip().casefold())

    def get(self, name: str) -> ProviderAdapter:
        key = (name or "").strip().casefold()
        adapter = self._adapters.get(key)
        if adapter is not None:
            return adapter
        fallback = self._adapters.get("mock")
        if fallback is not None:
            return fallback
        raise KeyError(f"no provider adapter registered for {name!r}")

    def describe(self, name: str) -> dict[str, Any]:
        adapter = self.get(name)
        return {
            "requested_name": name,
            "resolved_name": adapter.provider_name,
            **adapter.descriptor(),
        }

    def list_descriptors(self) -> list[dict[str, Any]]:
        return [
            {"resolved_name": name, **adapter.descriptor()}
            for name, adapter in sorted(self._adapters.items())
        ]

    def health(self, name: str) -> dict[str, Any]:
        return self.describe(name)
