"""OfflineRegressionEvaluator port (V3-4)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Mapping, Sequence


class OfflineRegressionEvaluator(ABC):
    @abstractmethod
    def evaluate(
        self,
        cases: Sequence[Mapping[str, Any]],
        config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError


__all__ = ["OfflineRegressionEvaluator"]
