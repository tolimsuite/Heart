"""V4-4 cold/hot storage tiering with archive side table and safe dry-run."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.ids import iso_now, new_id


class StorageTieringService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
        object_store: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.object_store = object_store
        self._tables = ("task_run", "audit_log", "event_store", "artifact", "generation_task")
        self._compact_fields: dict[str, dict[str, str]] = {
            "task_run": {"input_json": "{}", "output_json": "{}", "scope_json": "{}"},
            "generation_task": {
                "raw_prompt": "[archived]",
                "enhanced_prompt_json": "{}",
                "memory_refs_json": "[]",
                "quality_result_json": "{}",
                "result_json": "{}",
                "harness_selection_json": "{}",
            },
            "audit_log": {"detail_json": "{}"},
            "event_store": {"payload_json": "{}"},
            "artifact": {"metadata_json": "{}"},
        }

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "storage_tiering_enabled", False))

    def _has_created_at(self, table: str) -> bool:
        # All tiered tables have created_at by schema/migration (portable; avoids
        # SQLite-only PRAGMA table_info which would fail under PostgreSQL).
        return table in self._tables

    def _candidate_ids(self, tenant_id: str, table: str, cutoff: str) -> list[str]:
        if not self._has_created_at(table):
            return []
        try:
            rows = self.db.fetchall(
                f"SELECT id FROM {table} WHERE tenant_id = ? AND created_at < ? "
                "AND COALESCE(storage_tier, 'hot') = 'hot'",
                (tenant_id, cutoff),
            )
        except Exception:
            return []
        return [str(row["id"]) for row in rows]

    def run(
        self,
        *,
        tenant_id: str,
        days: int | None = None,
        dry_run: bool = True,
        requested_by: str = "storage-admin",
    ) -> dict[str, Any]:
        effective_days = max(1, int(days or getattr(self.settings, "storage_cold_after_days", 30) or 30))
        if not self.enabled:
            return {
                "enabled": False,
                "dry_run": bool(dry_run),
                "days": effective_days,
                "counts": {},
                "executed": False,
                "degraded": False,
                "message": "storage_tiering_disabled",
            }
        now = iso_now()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=effective_days)).isoformat()
        candidates: dict[str, list[str]] = {}
        counts: dict[str, int] = {}
        for table in self._tables:
            ids = self._candidate_ids(tenant_id, table, cutoff)
            candidates[table] = ids
            counts[table] = len(ids)
        executed = not bool(dry_run)
        errors: list[str] = []
        archive_prefix = str(getattr(self.settings, "storage_archive_prefix", "") or "").strip()
        if executed:
            for table, ids in candidates.items():
                for source_id in ids:
                    try:
                        row = self.db.fetchone(
                            f"SELECT * FROM {table} WHERE id = ? AND tenant_id = ?",
                            (source_id, tenant_id),
                        )
                        if not row:
                            continue
                        archived_json = json.dumps(dict(row), ensure_ascii=False, default=str)
                        use_object_store = self.object_store is not None and not archive_prefix
                        if use_object_store:
                            archive_uri = self.object_store.put_bytes(
                                f"archive/{tenant_id}/{table}/{source_id}.json",
                                archived_json.encode("utf-8"),
                                "application/json",
                            )
                        else:
                            archive_uri = (
                                archive_prefix.rstrip("/") + f"/{tenant_id}/{table}/{source_id}.json"
                                if archive_prefix
                                else f"archive://{tenant_id}/{table}/{source_id}.json"
                            )
                        existing = self.db.fetchone(
                            "SELECT id FROM storage_archive WHERE tenant_id = ? AND source_table = ? AND source_id = ?",
                            (tenant_id, table, source_id),
                        )
                        stored_archive_json = "{}" if use_object_store else archived_json
                        if existing:
                            self.db.execute(
                                "UPDATE storage_archive SET archived_json = ?, archive_uri = ?, "
                                "status = 'cold', archived_at = ? WHERE id = ?",
                                (stored_archive_json, archive_uri, now, existing["id"]),
                            )
                        else:
                            self.db.execute(
                                """
                                INSERT INTO storage_archive
                                  (id, tenant_id, source_table, source_id, archived_json,
                                   archive_uri, status, archived_at)
                                VALUES (?, ?, ?, ?, ?, ?, 'cold', ?)
                                """,
                                (new_id("archive"), tenant_id, table, source_id, stored_archive_json, archive_uri, now),
                            )
                        if use_object_store and table in self._compact_fields:
                            compact = self._compact_fields[table]
                            assignments = ", ".join(f"{col} = ?" for col in compact)
                            values = list(compact.values()) + ["cold", source_id, tenant_id]
                            self.db.execute(
                                f"UPDATE {table} SET {assignments}, storage_tier = ? "
                                "WHERE id = ? AND tenant_id = ?",
                                values,
                            )
                        else:
                            self.db.execute(
                                f"UPDATE {table} SET storage_tier = 'cold' WHERE id = ? AND tenant_id = ?",
                                (source_id, tenant_id),
                            )
                    except Exception as exc:
                        errors.append(f"{table}:{type(exc).__name__}")
        run_id = new_id("tiering")
        self.db.execute(
            """
            INSERT INTO storage_tiering_run
              (id, tenant_id, days, dry_run, status, counts_json, requested_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, tenant_id, effective_days, 1 if dry_run else 0,
                "degraded" if errors else "completed",
                json.dumps({"counts": counts, "errors": errors}, ensure_ascii=False),
                requested_by, now,
            ),
        )
        degraded = bool(errors)
        if self.audit is not None:
            try:
                self.audit.log(
                    "storage.tiering.run",
                    tenant_id=tenant_id,
                    user_id=requested_by,
                    trace_id=run_id,
                    resource_type="storage_tiering_run",
                    resource_id=run_id,
                    status="warning" if degraded else "ok",
                    detail={
                        "run_id": run_id,
                        "days": effective_days,
                        "dry_run": bool(dry_run),
                        "executed": executed,
                        "counts": counts,
                        "degraded": degraded,
                        "errors": errors[:20],
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("storage.tiering.run", dry_run=str(bool(dry_run)).lower())
                if degraded:
                    self.metrics.incr("storage.tiering.degraded")
            except Exception:
                pass
        return {
            "enabled": True,
            "run_id": run_id,
            "id": run_id,
            "tenant_id": tenant_id,
            "dry_run": bool(dry_run),
            "days": effective_days,
            "cutoff": cutoff,
            "counts": counts,
            "executed": executed,
            "degraded": degraded,
            "errors": errors,
        }

    def status(self, tenant_id: str) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for table in self._tables:
            try:
                row = self.db.fetchone(
                    f"SELECT COUNT(*) AS n FROM {table} WHERE tenant_id = ? AND storage_tier = 'cold'",
                    (tenant_id,),
                ) or {}
            except Exception:
                row = {}
            counts[table] = int(row.get("n") or 0)
        try:
            archive = self.db.fetchone(
                "SELECT COUNT(*) AS n FROM storage_archive WHERE tenant_id = ?", (tenant_id,)
            ) or {}
        except Exception:
            archive = {}
        try:
            latest = self.db.fetchone(
                "SELECT * FROM storage_tiering_run WHERE tenant_id = ? ORDER BY created_at DESC LIMIT 1",
                (tenant_id,),
            )
        except Exception:
            latest = None
        try:
            latest_public = dict(latest) if latest else None
            if latest_public and latest_public.get("counts_json"):
                parsed = json.loads(latest_public.pop("counts_json"))
                if isinstance(parsed, dict) and "counts" in parsed:
                    latest_public["counts"] = parsed.get("counts") or {}
                    latest_public["errors"] = parsed.get("errors") or []
                else:
                    latest_public["counts"] = parsed
        except Exception:
            latest_public = None
        return {
            "enabled": self.enabled,
            "tenant_id": tenant_id,
            "cold_after_days": int(getattr(self.settings, "storage_cold_after_days", 30) or 30),
            "archive_prefix": getattr(self.settings, "storage_archive_prefix", None),
            "cold_counts": counts,
            "archive_count": int(archive.get("n") or 0),
            "last_run": latest_public,
            "degraded": False,
        }

    def restore(
        self,
        *,
        tenant_id: str,
        source_table: str,
        source_id: str,
        requested_by: str = "storage-admin",
    ) -> dict[str, Any]:
        """Restore one archived row from cold back to hot using archive metadata."""

        if source_table not in self._tables:
            raise ValueError(f"unsupported source table: {source_table}")
        archive = self.get_archive(tenant_id, source_table, source_id)
        if archive is None:
            raise KeyError(f"storage archive not found: {source_table}:{source_id}")
        row = self.db.fetchone(
            f"SELECT storage_tier FROM {source_table} WHERE id = ? AND tenant_id = ?",
            (source_id, tenant_id),
        )
        if row is None:
            raise KeyError(f"archived source row not found: {source_table}:{source_id}")
        changed = (
            str(row.get("storage_tier") or "hot") != "hot"
            or str(archive.get("status") or "") != "restored"
        )
        if changed:
            archive_payload: dict[str, Any] = {}
            try:
                parsed = json.loads(archive.get("archived_json") or "{}")
                if isinstance(parsed, dict):
                    archive_payload = parsed
            except (TypeError, ValueError):
                archive_payload = {}
            if (
                not archive_payload.get("id")
                and self.object_store is not None
                and archive.get("archive_uri")
            ):
                try:
                    raw = self.object_store.read_bytes(str(archive["archive_uri"]))
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict):
                        archive_payload = parsed
                except Exception:
                    archive_payload = {}
            restore_fields = {
                key: archive_payload[key]
                for key in self._compact_fields.get(source_table, {})
                if key in archive_payload
            }
            if restore_fields:
                assignments = ", ".join(f"{col} = ?" for col in restore_fields)
                self.db.execute(
                    f"UPDATE {source_table} SET {assignments}, storage_tier = 'hot' "
                    "WHERE id = ? AND tenant_id = ?",
                    [*restore_fields.values(), source_id, tenant_id],
                )
            else:
                self.db.execute(
                    f"UPDATE {source_table} SET storage_tier = 'hot' WHERE id = ? AND tenant_id = ?",
                    (source_id, tenant_id),
                )
            self.db.execute(
                "UPDATE storage_archive SET status = 'restored' WHERE id = ?",
                (archive["id"],),
            )
            if self.audit is not None:
                try:
                    self.audit.log(
                        "storage.tiering.restore",
                        tenant_id=tenant_id,
                        user_id=requested_by,
                        trace_id=str(archive["id"]),
                        resource_type="storage_archive",
                        resource_id=str(archive["id"]),
                        status="ok",
                        detail={"source_table": source_table, "source_id": source_id},
                    )
                except Exception:
                    pass
            if self.metrics is not None:
                try:
                    self.metrics.incr("storage.tiering.restore")
                except Exception:
                    pass
        return {
            "restored": True,
            "changed": changed,
            "tenant_id": tenant_id,
            "source_table": source_table,
            "source_id": source_id,
            "storage_tier": "hot",
            "archive_id": archive["id"],
            "archive_uri": archive.get("archive_uri"),
            "archive_status": "restored",
        }

    def purge_restored_archive(
        self,
        *,
        tenant_id: str,
        source_table: str,
        source_id: str,
        requested_by: str = "storage-admin",
    ) -> dict[str, Any]:
        """Delete a restored archive copy while leaving the hot source row intact."""

        if source_table not in self._tables:
            raise ValueError(f"unsupported source table: {source_table}")
        archive = self.get_archive(tenant_id, source_table, source_id)
        if archive is None:
            raise KeyError(f"storage archive not found: {source_table}:{source_id}")
        if str(archive.get("status") or "") != "restored":
            raise ValueError("archive must be restored before purge")
        archived_object_deleted = False
        if self.object_store is not None and archive.get("archive_uri"):
            try:
                archived_object_deleted = bool(self.object_store.delete(str(archive["archive_uri"])))
            except Exception:
                archived_object_deleted = False
        self.db.execute("DELETE FROM storage_archive WHERE id = ?", (archive["id"],))
        if self.audit is not None:
            try:
                self.audit.log(
                    "storage.archive.purged",
                    tenant_id=tenant_id,
                    user_id=requested_by,
                    trace_id=str(archive["id"]),
                    resource_type="storage_archive",
                    resource_id=str(archive["id"]),
                    status="ok",
                    detail={"source_table": source_table, "source_id": source_id},
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("storage.archive.purged")
            except Exception:
                pass
        return {
            "purged": True,
            "tenant_id": tenant_id,
            "source_table": source_table,
            "source_id": source_id,
            "archive_id": archive["id"],
        }

    def get_archive(self, tenant_id: str, source_table: str, source_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM storage_archive WHERE tenant_id = ? AND source_table = ? AND source_id = ?",
            (tenant_id, source_table, source_id),
        )
        if not row:
            return None
        return dict(row)

    def metrics_summary(self) -> dict[str, Any]:
        try:
            cold = sum(
                int((self.db.fetchone(f"SELECT COUNT(*) AS n FROM {t} WHERE storage_tier = 'cold'") or {}).get("n") or 0)
                for t in self._tables
            )
            archive = int((self.db.fetchone("SELECT COUNT(*) AS n FROM storage_archive") or {}).get("n") or 0)
        except Exception:
            cold, archive = 0, 0
        return {"cold_records": cold, "archived_records": archive, "enabled": self.enabled}


__all__ = ["StorageTieringService"]
