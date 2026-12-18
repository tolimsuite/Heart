from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable


class TaskEngine(ABC):
    mode: str = "unknown"

    @abstractmethod
    def submit(self, task_id: str, run: Callable[[], Any]) -> Any:
        raise NotImplementedError
