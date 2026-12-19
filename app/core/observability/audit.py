from __future__ import annotations

import json
from typing import Any

from app.domain.ids import iso_now, new_id
from app.infrastructure.persistence.database import Database
from app.core.observability.logging import redact_mapping


class AuditService:
    """Small append-only audit trail used by every gateway stage."""

    def __init__(self, db: Database) -> None:
        self.db = db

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
    ) -> str:
        audit_id = new_id("audit")
        self.db.execute(
            """
            INSERT INTO audit_log
              (id, tenant_id, user_id, trace_id, action, resource_type,
               resource_id, status, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                tenant_id,
                user_id,
                trace_id,
                action,
                resource_type,
                resource_id,
                status,
                json.dumps(
                    redact_mapping(detail or {}), ensure_ascii=False, default=str
                ),
                iso_now(),
            ),
        )
        return audit_id

    def list_by_trace(self, trace_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT * FROM audit_log WHERE trace_id = ? ORDER BY created_at ASC",
            (trace_id,),
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["detail"] = json.loads(item.pop("detail_json") or "{}")
            result.append(item)
        return result
