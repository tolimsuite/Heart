from __future__ import annotations

from typing import Any, Protocol


class AuditPort(Protocol):
    def log(
        self,
        action: str,
        *,
        tenant_id: str,
        user_id: str,
        trace_id: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        status: str = "ok",
        detail: dict[str, Any] | None = None,
    ) -> str: ...

    def list_by_trace(self, trace_id: str) -> list[dict[str, Any]]: ...
