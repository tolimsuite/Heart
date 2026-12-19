"""ModelRouter port (V3-2)."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.models.model_routing import RoutingContext, RoutingDecision


class ModelRouter(ABC):
    @abstractmethod
    def select(self, context: RoutingContext) -> RoutingDecision:
        raise NotImplementedError


__all__ = ["ModelRouter"]
