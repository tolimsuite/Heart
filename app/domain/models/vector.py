from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class VectorHit:
    item_id: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)
    text: str = ""
