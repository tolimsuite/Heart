from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.models.vector import VectorHit


class VectorStore(ABC):
    """Replaceable vector store boundary."""

    @abstractmethod
    def upsert(
        self,
        item_id: str,
        text: str,
        metadata: dict | None = None,
        vector: list[float] | None = None,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def search(
        self,
        query_text: str,
        top_k: int = 10,
        filters: dict | None = None,
        query_vector: list[float] | None = None,
    ) -> list[VectorHit]:
        raise NotImplementedError

    @abstractmethod
    def filter_search(
        self, filters: dict | None = None, top_k: int = 100
    ) -> list[VectorHit]:
        raise NotImplementedError

    @abstractmethod
    def delete(self, item_id: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        raise NotImplementedError
