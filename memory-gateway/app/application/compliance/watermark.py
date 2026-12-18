"""V4-3 AIGC watermark/provenance sidecar service."""

from __future__ import annotations

import json
from typing import Any, Mapping

from app.domain.ids import iso_now, new_id, sha256_text


class AigcWatermarkService:
    def __init__(self, db: Any, settings: Any, *, audit: Any | None = None, metrics: Any | None = None) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics

    @property
    def enabled(self) -> bool:
        return bool(
            getattr(self.settings, "compliance_enabled", True)
            and getattr(self.settings, "aigc_watermark_enabled", False)
        )

    @property
    def mode(self) -> str:
        value = str(getattr(self.settings, "aigc_watermark_mode", "metadata") or "metadata").strip().casefold()
        return value if value in {"metadata", "visible", "both"} else "metadata"

    def _content_hash(self, response: Mapping[str, Any], task_id: str) -> str:
        content = response.get("content")
        if content is None:
            content = response.get("text")
        if content is None:
            content = json.dumps(
                {
                    "task_id": task_id,
                    "status": response.get("status"),
                    "quality": response.get("quality_result"),
                },
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
        return sha256_text(str(content))

    def apply_to_response(
        self,
        *,
        tenant_id: str,
        task_id: str,
        response: dict[str, Any],
        provider: str | None = None,
        model: str | None = None,
        harness_version: str | None = None,
        memory_refs: list[Any] | None = None,
        artifact_id: str | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        mode = self.mode
        now = iso_now()
        content_hash = self._content_hash(response, task_id)
        refs: list[str] = []
        for ref in memory_refs or []:
            if isinstance(ref, Mapping):
                value = ref.get("memory_id") or ref.get("id")
            else:
                value = getattr(ref, "memory_id", None) or getattr(ref, "id", None)
            if value:
                refs.append(str(value))
        watermark = {
            "enabled": True,
            "aigc_label": "AIGC",
            "label": "AI生成",
            "mode": mode,
            "task_id": task_id,
            "tenant_id": tenant_id,
            "provider": provider,
            "model": model,
            "harness_version": harness_version,
            "generated_at": now,
            "content_hash": content_hash,
            "memory_refs": refs,
            "provenance": "memory-gateway-sidecar",
        }
        if mode in {"visible", "both"}:
            watermark["visible_watermark"] = {
                "text": "AI生成",
                "placement": "sidecar_metadata_placeholder",
                "note": "visible watermark sidecar placeholder; upstream media unchanged",
            }
        provenance_id = new_id("prov")
        self.db.execute(
            """
            INSERT INTO aigc_provenance
              (id, tenant_id, task_id, artifact_id, content_hash, provider, model,
               harness_version, memory_refs_json, watermark_mode,
               watermark_json, aigc_label, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'AIGC', ?)
            """,
            (
                provenance_id,
                tenant_id,
                task_id,
                artifact_id,
                content_hash,
                provider,
                model,
                harness_version,
                json.dumps(refs, ensure_ascii=False),
                mode,
                json.dumps(watermark, ensure_ascii=False, default=str),
                now,
            ),
        )
        watermark["provenance_id"] = provenance_id
        response["aigc_watermark"] = watermark
        if artifact_id:
            response.setdefault("aigc_artifacts", []).append(
                {"artifact_id": artifact_id, "provenance_id": provenance_id}
            )
        if self.audit is not None:
            try:
                self.audit.log(
                    "aigc.watermark.applied",
                    tenant_id=tenant_id,
                    user_id="watermark-service",
                    trace_id=task_id,
                    resource_type="aigc_provenance",
                    resource_id=provenance_id,
                    status="ok",
                    detail={
                        "provenance_id": provenance_id,
                        "task_id": task_id,
                        "mode": mode,
                        "content_hash": content_hash,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("aigc.watermark.applied", mode=mode)
            except Exception:
                pass
        return watermark

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            watermark = json.loads(row.get("watermark_json") or "{}")
        except (TypeError, ValueError):
            watermark = {}
        try:
            refs = json.loads(row.get("memory_refs_json") or "[]")
        except (TypeError, ValueError):
            refs = []
        return {
            "provenance_id": row["id"],
            "id": row["id"],
            "tenant_id": row.get("tenant_id"),
            "task_id": row.get("task_id"),
            "artifact_id": row.get("artifact_id"),
            "content_hash": row.get("content_hash"),
            "provider": row.get("provider"),
            "model": row.get("model"),
            "harness_version": row.get("harness_version"),
            "version": row.get("harness_version"),
            "memory_refs": refs if isinstance(refs, list) else [],
            "watermark_mode": row.get("watermark_mode"),
            "aigc_label": row.get("aigc_label") or "AIGC",
            "watermark": watermark if isinstance(watermark, dict) else {},
            "created_at": row.get("created_at"),
        }

    def query(
        self,
        tenant_id: str,
        *,
        task_id: str | None = None,
        artifact_id: str | None = None,
        content_hash: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if task_id:
            conditions.append("task_id = ?")
            params.append(task_id)
        if artifact_id:
            conditions.append("artifact_id = ?")
            params.append(artifact_id)
        if content_hash:
            conditions.append("content_hash = ?")
            params.append(content_hash)
        rows = self.db.fetchall(
            "SELECT * FROM aigc_provenance WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [self._public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}


__all__ = ["AigcWatermarkService"]
