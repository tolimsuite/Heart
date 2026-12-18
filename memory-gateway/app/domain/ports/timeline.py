"""Timeline port for temporal memory (Graphiti-style, optional)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.domain.models.memory import MemoryItem


class TimelinePort(ABC):
    """Records fact validity, transaction time and supersede relations."""

    @abstractmethod
    def supersede(
        self,
        old: MemoryItem,
        new: MemoryItem,
        *,
        reason: str = "new_fact",
        conflict: bool = False,
    ) -> MemoryItem:
        raise NotImplementedError

    @abstractmethod
    def invalidate(
        self,
        memory: MemoryItem,
        *,
        reason: str,
        effective_at: str | None = None,
        status: str = "decayed",
    ) -> MemoryItem:
        raise NotImplementedError

    @abstractmethod
    def status(self) -> dict[str, Any]:
        raise NotImplementedError
