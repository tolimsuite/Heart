from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from app.domain.models.memory import MemoryItem, MemorySearchHit


class MemoryBackend(ABC):
    """Mem0-shaped boundary: add / search / get / update / delete."""

    @abstractmethod
    def add(self, memory: MemoryItem | dict[str, Any]) -> MemoryItem:
        raise NotImplementedError

    @abstractmethod
    def search(
        self, query: str, filters: dict[str, Any] | None, top_k: int
    ) -> list[MemorySearchHit]:
        raise NotImplementedError

    @abstractmethod
    def get(self, memory_id: str) -> MemoryItem | None:
        raise NotImplementedError

    @abstractmethod
    def update(self, memory_id: str, content: str, **fields: Any) -> MemoryItem:
        raise NotImplementedError

    @abstractmethod
    def delete(self, memory_id: str) -> MemoryItem:
        raise NotImplementedError


class MemoryWriterPort(Protocol):
    def write(self, **kwargs: Any) -> Any: ...
