from __future__ import annotations

import hashlib
from typing import Any

from app.domain.ids import iso_now


_OWNED_SCHEMES = ("local://", "local:", "s3://", "minio://")


class ArtifactObjectReconciler:
    """Verifies artifact rows against object bytes and records drift explicitly.

    Verification is read-only by default. When repair_metadata is true only
    the derived sha256/size metadata is re-baselined; missing objects are never
    invented or deleted automatically.
    """

    def __init__(
        self,
        db: Any,
        object_store: Any,
        *,
        audit: Any = None,
        metrics: Any = None,
    ) -> None:
        self.db = db
        self.object_store = object_store
        self.audit = audit
        self.metrics = metrics

    @staticmethod
    def _is_owned_uri(uri: str) -> bool:
        return str(uri or "").strip().startswith(_OWNED_SCHEMES)

    def reconcile(
        self,
        tenant_id: str | None = None,
        *,
        limit: int = 500,
        repair_metadata: bool = False,
        requested_by: str = "object-reconciler",
    ) -> dict[str, Any]:
        effective_limit = max(1, min(int(limit or 500), 5000))
        sql = "SELECT id, tenant_id, uri, sha256, size_bytes FROM artifact"
        params: list[Any] = []
        if tenant_id:
            sql += " WHERE tenant_id = ?"
            params.append(tenant_id)
        sql += " ORDER BY created_at ASC, id ASC LIMIT ?"
        params.append(effective_limit)
        rows = self.db.fetchall(sql, params)

        checked = 0
        existing = 0
        ignored_external = 0
        missing_ids: list[str] = []
        mismatch_ids: list[str] = []
        repaired_ids: list[str] = []
        errors: list[dict[str, str]] = []
        repairs: list[tuple[str, str, int, str, int]] = []

        for row in rows:
            artifact_id = str(row.get("id"))
            uri = str(row.get("uri") or "")
            if not self._is_owned_uri(uri):
                ignored_external += 1
                continue
            checked += 1
            try:
                present = bool(self.object_store.exists(uri))
            except Exception as exc:
                errors.append({"artifact_id": artifact_id, "stage": "exists", "error": type(exc).__name__})
                continue
            if not present:
                missing_ids.append(artifact_id)
                continue
            existing += 1
            try:
                payload = self.object_store.read_bytes(uri)
            except Exception as exc:
                errors.append({"artifact_id": artifact_id, "stage": "read", "error": type(exc).__name__})
                continue
            actual_sha = hashlib.sha256(payload).hexdigest()
            actual_size = len(payload)
            recorded_sha = str(row.get("sha256") or "")
            recorded_size = int(row.get("size_bytes") or 0)
            sha_differs = bool(recorded_sha) and recorded_sha.lower() != actual_sha
            size_differs = bool(recorded_size) and recorded_size != actual_size
            metadata_missing = not recorded_sha or (recorded_size == 0 and actual_size > 0)
            if sha_differs or size_differs or metadata_missing:
                mismatch_ids.append(artifact_id)
                if repair_metadata:
                    repairs.append((actual_sha, artifact_id, actual_size, recorded_sha, recorded_size))

        if repairs:
            with self.db.transaction():
                for actual_sha, artifact_id, actual_size, recorded_sha, recorded_size in repairs:
                    self.db.execute(
                        "UPDATE artifact SET sha256 = ?, size_bytes = ? WHERE id = ?",
                        (actual_sha, actual_size, artifact_id),
                    )
                    repaired_ids.append(artifact_id)
                    self._audit_repair(
                        tenant_id=tenant_id,
                        artifact_id=artifact_id,
                        actor=requested_by,
                        recorded_sha=recorded_sha,
                        recorded_size=recorded_size,
                        actual_sha=actual_sha,
                        actual_size=actual_size,
                    )

        consistent = not missing_ids and not mismatch_ids and not errors
        result: dict[str, Any] = {
            "tenant_id": tenant_id,
            "checked": checked,
            "existing": existing,
            "missing": len(missing_ids),
            "metadata_mismatch": len(mismatch_ids),
            "repaired_metadata": len(repaired_ids),
            "errors": errors,
            "ignored_external": ignored_external,
            "consistent": consistent,
            "missing_artifact_ids": missing_ids[:200],
            "metadata_mismatch_ids": mismatch_ids[:200],
            "repaired_artifact_ids": repaired_ids[:200],
            "completed_at": iso_now(),
        }
        if self.metrics is not None:
            try:
                self.metrics.incr("storage.artifact_reconcile.checked", checked)
                self.metrics.incr("storage.artifact_reconcile.missing", len(missing_ids))
                self.metrics.incr("storage.artifact_reconcile.metadata_mismatch", len(mismatch_ids))
                self.metrics.incr("storage.artifact_reconcile.repaired", len(repaired_ids))
                self.metrics.incr("storage.artifact_reconcile.errors", len(errors))
            except Exception:
                pass
        if self.audit is not None:
            self.audit.log(
                "storage.object_reconcile.completed",
                tenant_id=tenant_id or "all",
                user_id=requested_by,
                trace_id="object-reconcile",
                resource_type="artifact_object_reconciliation",
                resource_id=tenant_id or "all",
                status="ok" if consistent else "degraded",
                detail={
                    "checked": checked,
                    "existing": existing,
                    "missing": len(missing_ids),
                    "metadata_mismatch": len(mismatch_ids),
                    "repaired_metadata": len(repaired_ids),
                    "errors": len(errors),
                },
            )
        return result

    def _audit_repair(
        self,
        *,
        tenant_id: str | None,
        artifact_id: str,
        actor: str,
        recorded_sha: str,
        recorded_size: int,
        actual_sha: str,
        actual_size: int,
    ) -> None:
        if self.audit is None:
            return
        self.audit.log(
            "storage.object_reconcile.metadata_repaired",
            tenant_id=tenant_id or "all",
            user_id=actor,
            trace_id="object-reconcile",
            resource_type="artifact",
            resource_id=artifact_id,
            detail={
                "recorded_sha256": recorded_sha,
                "recorded_size_bytes": recorded_size,
                "actual_sha256": actual_sha,
                "actual_size_bytes": actual_size,
            },
        )


__all__ = ["ArtifactObjectReconciler"]
