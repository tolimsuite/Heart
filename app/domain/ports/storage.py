from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any


class ObjectStore(ABC):
    """Replaceable object storage boundary. Local files in V1, S3/OSS later."""

    @abstractmethod
    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> str:
        raise NotImplementedError

    @abstractmethod
    def read_bytes(self, uri: str) -> bytes:
        raise NotImplementedError

    @abstractmethod
    def exists(self, uri: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def delete(self, uri: str) -> bool:
        raise NotImplementedError

    def put_text(self, key: str, text: str, content_type: str = "text/plain") -> str:
        return self.put_bytes(key, text.encode("utf-8"), content_type)

    def put_json(self, key: str, value: Any) -> str:
        return self.put_text(
            key,
            json.dumps(value, ensure_ascii=False, indent=2, default=str),
            "application/json",
        )
