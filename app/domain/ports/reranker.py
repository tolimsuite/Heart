"""Reranker port for V3 hybrid recall."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from app.domain.models.memory import MemorySearchHit


class Reranker(ABC):
    """Rerank recall candidates (query, candidates, top_k)."""

    @abstractmethod
    def rerank(
        self,
        query: str,
        candidates: Sequence[MemorySearchHit],
        top_k: int = 5,
    ) -> list[MemorySearchHit]:
        raise NotImplementedError
