from __future__ import annotations

import json
from typing import Any

from app.domain.ids import iso_now


class ModelRegistryChangeLog:
    def __init__(self, db: Any) -> None:
        self.db = db

    def current_revision(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(MAX(revision), 0) AS revision FROM model_registry_change"
        )
        return int((row or {}).get("revision") or 0)

    def changes_since(self, since: int) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT revision, route_key, change_type FROM model_registry_change "
            "WHERE revision > ? ORDER BY revision ASC",
            (int(since),),
        )
        return [
            {
                "revision": int(row.get("revision") or 0),
                "route_key": str(row.get("route_key") or ""),
                "change_type": str(row.get("change_type") or ""),
            }
            for row in rows
        ]

    def append(
        self,
        *,
        route_key: str,
        change_type: str,
        actor: str,
        source: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        with self.db.transaction():
            return self._append(
                route_key=route_key,
                change_type=change_type,
                actor=actor,
                source=source,
                detail=detail,
            )

    def append_many(
        self,
        entries: list[dict[str, Any]],
        *,
        actor: str,
        source: str,
    ) -> list[int]:
        revisions: list[int] = []
        with self.db.transaction():
            for entry in entries:
                revisions.append(
                    self._append(
                        route_key=str(entry.get("route_key") or ""),
                        change_type=str(entry.get("change_type") or ""),
                        actor=actor,
                        source=source,
                        detail=entry.get("detail"),
                    )
                )
        return revisions

    def _append(
        self,
        *,
        route_key: str,
        change_type: str,
        actor: str,
        source: str,
        detail: dict[str, Any] | None,
    ) -> int:
        previous = self.db.fetchone(
            "SELECT COALESCE(MAX(revision), 0) AS revision "
            "FROM model_registry_change WHERE route_key = ?",
            (route_key,),
        )
        previous_revision = int((previous or {}).get("revision") or 0)
        detail_json = json.dumps(
            detail or {}, sort_keys=True, ensure_ascii=False, default=str
        )
        row = self.db.fetchone(
            "INSERT INTO model_registry_change "
            "(route_key, change_type, previous_revision, changed_at, actor, source, detail_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING revision",
            (
                route_key,
                change_type,
                previous_revision,
                iso_now(),
                actor,
                source,
                detail_json,
            ),
        )
        revision = int((row or {}).get("revision") or 0)
        if revision <= 0:
            raise RuntimeError("model_registry_change_revision_missing")
        return revision


__all__ = ["ModelRegistryChangeLog"]
