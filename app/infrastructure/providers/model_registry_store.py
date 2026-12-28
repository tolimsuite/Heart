from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from app.domain.errors import ConflictError
from app.domain.ids import iso_now
from app.domain.models.model_registry import ModelEntry, ModelRegistry
from app.infrastructure.providers.model_registry import (
    load_model_registry,
    resolve_model_registry_paths,
)
from app.infrastructure.providers.model_registry_change_log import (
    ModelRegistryChangeLog,
)


def _deterministic_version(
    base: ModelRegistry,
    models: list[ModelEntry],
    rows: list[dict[str, Any]],
) -> str:
    document = {
        "base_version": base.version,
        "degraded": bool(base.degraded),
        "degradation_reason": base.degradation_reason,
        "models": [entry.model_dump(mode="json") for entry in models],
        "overrides": [
            {
                "route_key": row.get("route_key"),
                "revision": int(row.get("revision") or 0),
                "status": row.get("status"),
                "enabled": bool(row.get("enabled")),
                "updated_at": row.get("updated_at"),
            }
            for row in sorted(rows, key=lambda item: str(item.get("route_key") or ""))
        ],
    }
    serialized = json.dumps(
        document,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return f"{base.version}-{digest}"


class ModelRegistryStore:
    """Live model registry view: config baseline merged with database overrides."""

    def __init__(
        self,
        settings: Any,
        db: Any,
        tracker: Any = None,
        *,
        refresh_interval_seconds: float = 2.0,
    ) -> None:
        self.settings = settings
        self.db = db
        self.tracker = tracker
        self._refresh_seconds = max(0.0, float(refresh_interval_seconds))
        self._lock = threading.RLock()
        self._last_check = 0.0
        self._fingerprint: tuple[int, int, str] = (0, 0, "")
        self._base_snapshot = ModelRegistry(source="config")
        self._snapshot = ModelRegistry(source="config")
        self._change_log = ModelRegistryChangeLog(db)
        self._revision_log_ready = False
        self._reload_locked()

    def _load_base(self) -> ModelRegistry:
        return load_model_registry(self.settings, self.tracker)

    def _base_updated_at(self) -> str | None:
        try:
            paths = resolve_model_registry_paths(self.settings)
            stamps = [
                path.stat().st_mtime
                for path in paths
                if path.is_file()
            ]
        except OSError:
            return None
        if not stamps:
            return None
        return datetime.fromtimestamp(max(stamps), tz=timezone.utc).isoformat(
            timespec="seconds"
        )

    @staticmethod
    def _decode_payload(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            return dict(value)
        if isinstance(value, str):
            data = json.loads(value)
            if isinstance(data, dict):
                return data
        raise ValueError("model_registry_override_payload_invalid")

    @classmethod
    def _decode_row(cls, row: dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["payload"] = cls._decode_payload(item.pop("payload_json"))
        item["revision"] = int(item.get("revision") or 0)
        item["enabled"] = bool(item.get("enabled"))
        return item

    def _override_rows(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT route_key, payload_json, revision, status, enabled, source,
                   created_by, updated_by, created_at, updated_at
              FROM model_registry_override
             ORDER BY route_key ASC
            """
        )
        return [self._decode_row(dict(row)) for row in rows]

    def _override_fingerprint(self) -> tuple[int, int, str]:
        row = self.db.fetchone(
            """
            SELECT COUNT(*) AS count,
                   COALESCE(SUM(revision), 0) AS revision_sum,
                   COALESCE(MAX(updated_at), '') AS updated_at
              FROM model_registry_override
            """
        )
        if not row:
            return (0, 0, "")
        return (
            int(row.get("count") or 0),
            int(row.get("revision_sum") or 0),
            str(row.get("updated_at") or ""),
        )

    @staticmethod
    def _entry_from_row(row: dict[str, Any]) -> ModelEntry:
        entry = ModelEntry.model_validate(row["payload"])
        status = str(row.get("status") or "").strip()
        if status:
            entry.status = status
        return entry

    def _compose(
        self, base: ModelRegistry, rows: list[dict[str, Any]]
    ) -> ModelRegistry:
        by_key = {str(row.get("route_key") or "").strip().casefold(): row for row in rows}
        used: set[str] = set()
        models: list[ModelEntry] = []
        for entry in base.models:
            key = str(entry.route_key or entry.key).strip().casefold()
            row = by_key.get(key)
            if row is None:
                models.append(entry)
                continue
            models.append(self._entry_from_row(row))
            used.add(key)
        for row in rows:
            key = str(row.get("route_key") or "").strip().casefold()
            if key in used:
                continue
            models.append(self._entry_from_row(row))
        source = f"{base.source}+database" if rows else base.source
        latest_override_update = max(
            (str(row.get("updated_at")) for row in rows if row.get("updated_at")),
            default=None,
        )
        return ModelRegistry(
            version=_deterministic_version(base, models, rows),
            models=models,
            source=source,
            degraded=bool(base.degraded),
            degradation_reason=base.degradation_reason,
            updated_at=latest_override_update or self._base_updated_at(),
        )

    @staticmethod
    def _model_digest(entry: ModelEntry) -> str:
        serialized = json.dumps(
            entry.model_dump(mode="json"),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _write_log_batch(
        self,
        *,
        version: str,
        previous_version: str | None,
        upsert_keys: list[str],
        removed_keys: list[str],
        digests: dict[str, str],
        bootstrap_keys: list[str],
        reason: str,
    ) -> None:
        changed_at = iso_now()
        for attempt in range(5):
            try:
                with self.db.transaction():
                    row = self.db.fetchone(
                        "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM model_registry_change_log"
                    )
                    seq = int((row or {}).get("max_seq") or 0) + 1
                    self.db.execute(
                        "INSERT INTO model_registry_change_log "
                        "(seq, version, previous_version, route_key, change, changed_at, reason) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (seq, version, previous_version, "", "anchor", changed_at, reason),
                    )
                    for change, keys in (("upsert", upsert_keys), ("removed", removed_keys)):
                        for key in keys:
                            seq += 1
                            self.db.execute(
                                "INSERT INTO model_registry_change_log "
                                "(seq, version, previous_version, route_key, change, changed_at, reason) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (seq, version, previous_version, key, change, changed_at, reason),
                            )
                    for key in removed_keys:
                        self.db.execute(
                            "DELETE FROM model_registry_change_state WHERE route_key = ?",
                            (key,),
                        )
                    for key in list(bootstrap_keys) + list(upsert_keys):
                        updated = self.db.execute_rowcount(
                            "UPDATE model_registry_change_state SET digest = ? WHERE route_key = ?",
                            (digests[key], key),
                        )
                        if updated <= 0:
                            self.db.execute(
                                "INSERT INTO model_registry_change_state (route_key, digest) VALUES (?, ?)",
                                (key, digests[key]),
                            )
                return
            except Exception:
                if attempt >= 4:
                    raise
                time.sleep(0.02 * (attempt + 1))

    def _record_registry_change_locked(self, snapshot: ModelRegistry) -> None:
        """Append durable change-log rows so `since` survives restarts and base edits."""

        digests = {
            str(entry.route_key): self._model_digest(entry) for entry in snapshot.models
        }
        state_rows = self.db.fetchall(
            "SELECT route_key, digest FROM model_registry_change_state"
        )
        previous = {
            str(row.get("route_key")): str(row.get("digest")) for row in state_rows
        }
        head = self.db.fetchone(
            "SELECT seq, version FROM model_registry_change_log ORDER BY seq DESC LIMIT 1"
        )
        if head is None:
            self._write_log_batch(
                version=snapshot.version,
                previous_version=None,
                upsert_keys=[],
                removed_keys=[],
                digests=digests,
                bootstrap_keys=list(digests.keys()),
                reason="bootstrap",
            )
            return
        upsert_keys = [
            key for key, digest in digests.items() if previous.get(key) != digest
        ]
        removed_keys = [key for key in previous if key not in digests]
        previous_version = str(head.get("version") or "")
        if previous_version == snapshot.version and not upsert_keys and not removed_keys:
            return
        self._write_log_batch(
            version=snapshot.version,
            previous_version=previous_version or None,
            upsert_keys=upsert_keys,
            removed_keys=removed_keys,
            digests=digests,
            bootstrap_keys=[],
            reason="refresh",
        )

    def _revision_detail(
        self,
        *,
        route_key: str,
        previous_entry: ModelEntry | None,
        current_entry: ModelEntry | None,
        registry_version: str,
        previous_registry_version: str,
    ) -> dict[str, Any]:
        return {
            "route_key": route_key,
            "digest": self._model_digest(current_entry) if current_entry else None,
            "previous_digest": (
                self._model_digest(previous_entry) if previous_entry else None
            ),
            "registry_version": registry_version,
            "previous_registry_version": previous_registry_version,
            "origin": "reload",
        }

    def _record_revision_change_locked(
        self,
        previous: ModelRegistry,
        current: ModelRegistry,
        *,
        actor: str,
        source: str,
    ) -> None:
        previous_by_key = {str(entry.route_key): entry for entry in previous.models}
        current_by_key = {str(entry.route_key): entry for entry in current.models}
        added = sorted(set(current_by_key) - set(previous_by_key))
        updated = sorted(
            key
            for key in set(current_by_key) & set(previous_by_key)
            if self._model_digest(current_by_key[key])
            != self._model_digest(previous_by_key[key])
        )
        removed = sorted(set(previous_by_key) - set(current_by_key))
        if not added and not updated and not removed:
            return
        entries: list[dict[str, Any]] = [
            {
                "route_key": "*",
                "change_type": "reloaded",
                "detail": {
                    "registry_version": current.version,
                    "previous_registry_version": previous.version,
                    "added": added,
                    "updated": updated,
                    "removed": removed,
                    "origin": "reload",
                },
            }
        ]
        for key in added:
            entries.append(
                {
                    "route_key": key,
                    "change_type": "created",
                    "detail": self._revision_detail(
                        route_key=key,
                        previous_entry=None,
                        current_entry=current_by_key[key],
                        registry_version=current.version,
                        previous_registry_version=previous.version,
                    ),
                }
            )
        for key in updated:
            entries.append(
                {
                    "route_key": key,
                    "change_type": "updated",
                    "detail": self._revision_detail(
                        route_key=key,
                        previous_entry=previous_by_key[key],
                        current_entry=current_by_key[key],
                        registry_version=current.version,
                        previous_registry_version=previous.version,
                    ),
                }
            )
        for key in removed:
            entries.append(
                {
                    "route_key": key,
                    "change_type": "deleted",
                    "detail": self._revision_detail(
                        route_key=key,
                        previous_entry=previous_by_key[key],
                        current_entry=None,
                        registry_version=current.version,
                        previous_registry_version=previous.version,
                    ),
                }
            )
        self._change_log.append_many(entries, actor=actor, source=source)

    def _reload_locked(
        self,
        *,
        actor: str = "system",
        source: str = "config",
        record_change: bool = True,
    ) -> None:
        base = self._load_base()
        rows = self._override_rows()
        previous = self._snapshot
        self._base_snapshot = base
        snapshot = self._compose(base, rows)
        self._record_registry_change_locked(snapshot)
        if self._revision_log_ready and record_change:
            self._record_revision_change_locked(
                previous, snapshot, actor=actor, source=source
            )
        self._snapshot = snapshot
        self._fingerprint = self._override_fingerprint()
        self._last_check = time.monotonic()
        self._revision_log_ready = True

    def reload(
        self,
        *,
        actor: str = "system",
        source: str = "config",
        record_change: bool = True,
    ) -> ModelRegistry:
        with self._lock:
            self._reload_locked(
                actor=actor, source=source, record_change=record_change
            )
            return self._snapshot

    def snapshot(self) -> ModelRegistry:
        with self._lock:
            now = time.monotonic()
            if now - self._last_check >= self._refresh_seconds:
                self._last_check = now
                fingerprint = self._override_fingerprint()
                if fingerprint != self._fingerprint:
                    self._reload_locked()
            return self._snapshot

    def changes_since(self, since: str) -> dict[str, Any] | None:
        """Return net effective-model changes since a known registry version, else None."""

        token = str(since or "").strip()
        if not token:
            return None
        with self._lock:
            snapshot = self.snapshot()
            anchor = self.db.fetchone(
                "SELECT MAX(seq) AS max_seq FROM model_registry_change_log WHERE version = ?",
                (token,),
            )
            if anchor is None or anchor.get("max_seq") is None:
                return None
            rows = self.db.fetchall(
                "SELECT route_key, change FROM model_registry_change_log "
                "WHERE seq > ? AND route_key <> '' ORDER BY seq ASC",
                (int(anchor["max_seq"]),),
            )
            latest: dict[str, str] = {}
            for row in rows:
                latest[str(row.get("route_key") or "")] = str(
                    row.get("change") or ""
                )
            by_key = {str(entry.route_key): entry for entry in snapshot.models}
            upserts: list[ModelEntry] = []
            removed: list[str] = []
            for key, change in sorted(latest.items()):
                if not key:
                    continue
                if change == "removed":
                    removed.append(key)
                elif change == "upsert":
                    entry = by_key.get(key)
                    if entry is None:
                        removed.append(key)
                    else:
                        upserts.append(entry)
            return {"snapshot": snapshot, "upserts": upserts, "removed": removed}

    def registry_revision(self) -> int:
        return self._change_log.current_revision()

    def changes_since_revision(self, since: int) -> list[dict[str, Any]]:
        return self._change_log.changes_since(int(since))

    def record_admin_change(
        self,
        route_key: str,
        change_type: str,
        *,
        actor: str,
        detail: dict[str, Any] | None = None,
        previous_entry: ModelEntry | None = None,
    ) -> int:
        entries = self._snapshot.by_route_key(route_key)
        entry = entries[0] if entries else None
        payload = {
            "route_key": route_key,
            "digest": (
                self._model_digest(entry)
                if entry is not None
                else (
                    self._model_digest(previous_entry)
                    if previous_entry is not None
                    else None
                )
            ),
            "previous_digest": (
                self._model_digest(previous_entry)
                if previous_entry is not None and entry is not None
                else None
            ),
            "registry_version": self._snapshot.version,
            "origin": "admin",
        }
        payload.update(detail or {})
        return self._change_log.append(
            route_key=route_key,
            change_type=change_type,
            actor=actor,
            source="admin",
            detail=payload,
        )

    @property
    def base_snapshot(self) -> ModelRegistry:
        with self._lock:
            return self._base_snapshot

    @property
    def version(self) -> str:
        return self.snapshot().version

    @property
    def updated_at(self) -> str | None:
        return self.snapshot().updated_at

    @property
    def source(self) -> str:
        return self.snapshot().source

    @property
    def degraded(self) -> bool:
        return bool(self.snapshot().degraded)

    @property
    def degradation_reason(self) -> str | None:
        return self.snapshot().degradation_reason

    @property
    def models(self) -> list[ModelEntry]:
        return self.snapshot().models

    def active_models(self) -> list[ModelEntry]:
        return self.snapshot().active_models()

    def by_provider(self, provider: str) -> list[ModelEntry]:
        return self.snapshot().by_provider(provider)

    def by_route_key(self, route_key: str) -> list[ModelEntry]:
        return self.snapshot().by_route_key(route_key)

    def has_route_key(self, route_key: str) -> bool:
        return self.snapshot().has_route_key(route_key)

    def find(self, key_or_provider: str) -> ModelEntry | None:
        return self.snapshot().find(key_or_provider)

    def find_provider_model(
        self, provider: str, model_name: str | None = None
    ) -> ModelEntry | None:
        return self.snapshot().find_provider_model(provider, model_name)

    def to_public(self) -> dict[str, Any]:
        return self.snapshot().to_public()

    def overrides(self) -> list[dict[str, Any]]:
        return self._override_rows()

    def get_override(self, route_key: str) -> dict[str, Any] | None:
        key = str(route_key or "").strip().casefold()
        if not key:
            return None
        for row in self._override_rows():
            if str(row.get("route_key") or "").strip().casefold() == key:
                return row
        return None

    def base_entry(self, route_key: str) -> ModelEntry | None:
        key = str(route_key or "").strip().casefold()
        if not key:
            return None
        for entry in self.base_snapshot.models:
            if str(entry.route_key or entry.key).strip().casefold() == key:
                return entry
        return None

    def insert_override(
        self, entry: ModelEntry, *, actor: str, source: str = "admin"
    ) -> dict[str, Any]:
        now = iso_now()
        status = str(entry.status or "active").strip() or "active"
        payload = json.dumps(
            entry.model_dump(mode="json", by_alias=True),
            ensure_ascii=False,
        )
        self.db.execute(
            """
            INSERT INTO model_registry_override
              (route_key, payload_json, revision, status, enabled, source,
               created_by, updated_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.route_key,
                payload,
                1,
                status,
                1 if status.casefold() == "active" else 0,
                source,
                actor,
                actor,
                now,
                now,
            ),
        )
        stored = self.get_override(entry.route_key)
        if stored is None:
            raise RuntimeError("model_registry_override_insert_failed")
        return stored

    def update_override(
        self,
        route_key: str,
        entry: ModelEntry,
        *,
        expected_revision: int,
        actor: str,
    ) -> dict[str, Any]:
        current = self.get_override(route_key)
        if current is None:
            raise LookupError("model_registry_override_missing")
        now = iso_now()
        status = str(entry.status or "active").strip() or "active"
        payload = json.dumps(
            entry.model_dump(mode="json", by_alias=True),
            ensure_ascii=False,
        )
        updated = self.db.execute_rowcount(
            """
            UPDATE model_registry_override
               SET payload_json = ?, revision = revision + 1, status = ?,
                   enabled = ?, updated_by = ?, updated_at = ?
             WHERE route_key = ? AND revision = ?
            """,
            (
                payload,
                status,
                1 if status.casefold() == "active" else 0,
                actor,
                now,
                str(current.get("route_key") or route_key),
                int(expected_revision),
            ),
        )
        stored = self.get_override(route_key)
        if updated <= 0 or stored is None:
            current_revision = int((stored or current).get("revision") or 0)
            raise ConflictError(
                "model registry revision conflict",
                details={
                    "route_key": route_key,
                    "expected_revision": int(expected_revision),
                    "current_revision": current_revision,
                },
            )
        return stored

    def delete_override(
        self, route_key: str, *, expected_revision: int
    ) -> dict[str, Any]:
        current = self.get_override(route_key)
        if current is None:
            raise LookupError("model_registry_override_missing")
        deleted = self.db.execute_rowcount(
            "DELETE FROM model_registry_override WHERE route_key = ? AND revision = ?",
            (
                str(current.get("route_key") or route_key),
                int(expected_revision),
            ),
        )
        if deleted <= 0:
            latest = self.get_override(route_key)
            if latest is None:
                raise LookupError("model_registry_override_missing")
            raise ConflictError(
                "model registry revision conflict",
                details={
                    "route_key": str(latest.get("route_key") or route_key),
                    "expected_revision": int(expected_revision),
                    "current_revision": int(latest.get("revision") or 0),
                },
            )
        return current


__all__ = ["ModelRegistryStore"]
