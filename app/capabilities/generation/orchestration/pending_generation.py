from __future__ import annotations

import json
from typing import Any

from app.domain.ids import iso_now


class GenerationPendingStore:
    """Durable resume context for generation tasks waiting on a provider."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def save(
        self,
        *,
        task_id: str,
        tenant_id: str,
        provider: str,
        provider_task_id: str,
        state: dict[str, Any],
    ) -> None:
        now = iso_now()
        existing = self.db.fetchone(
            "SELECT created_at FROM generation_pending WHERE task_id = ?",
            (task_id,),
        )
        created_at = str(existing.get("created_at")) if existing else now
        self.db.execute(
            "INSERT INTO generation_pending "
            "(task_id, tenant_id, provider, provider_task_id, state_json, "
            " callback_event_id, poll_attempts, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, 0, ?, ?) "
            "ON CONFLICT(task_id) DO UPDATE SET "
            " tenant_id = excluded.tenant_id, provider = excluded.provider, "
            " provider_task_id = excluded.provider_task_id, "
            " state_json = excluded.state_json, updated_at = excluded.updated_at",
            (
                task_id,
                tenant_id,
                provider,
                provider_task_id,
                json.dumps(state, ensure_ascii=False, default=str),
                created_at,
                now,
            ),
        )

    def load(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM generation_pending WHERE task_id = ?", (task_id,)
        )
        if not row:
            return None
        try:
            state = json.loads(row.get("state_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            state = {}
        return {**row, "state": state if isinstance(state, dict) else {}}

    def delete(self, task_id: str) -> None:
        self.db.execute("DELETE FROM generation_pending WHERE task_id = ?", (task_id,))

    def claim_callback(self, task_id: str, event_id: str) -> bool:
        now = iso_now()
        updated = self.db.fetchone(
            "UPDATE generation_pending SET callback_event_id = ?, updated_at = ? "
            "WHERE task_id = ? AND callback_event_id IS NULL RETURNING task_id",
            (event_id, now, task_id),
        )
        return updated is not None

    def record_poll(self, task_id: str) -> None:
        self.db.execute(
            "UPDATE generation_pending SET poll_attempts = poll_attempts + 1, "
            "callback_event_id = NULL, updated_at = ? WHERE task_id = ?",
            (iso_now(), task_id),
        )

    def list_waiting(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT task_id FROM generation_pending WHERE callback_event_id IS NULL "
            "ORDER BY updated_at, task_id LIMIT ?",
            (max(1, int(limit)),),
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            pending = self.load(str(row["task_id"]))
            if pending is not None:
                result.append(pending)
        return result


__all__ = ["GenerationPendingStore"]
