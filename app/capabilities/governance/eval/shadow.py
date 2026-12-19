"""V3-4 shadow / AB evaluation sampling records (never mutates primary response)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from app.domain.ids import iso_now, new_id


class ShadowEvalService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
        event_bus: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.event_bus = event_bus

    @staticmethod
    def sample_bucket(
        tenant_id: str, user_id: str, task_id: str, trace_id: str = ""
    ) -> float:
        material = f"{tenant_id}:{user_id}:{task_id}:{trace_id}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return int(digest[:8], 16) / float(0xFFFFFFFF)

    @staticmethod
    def _explicit_marker(options: Mapping[str, Any] | None) -> bool:
        value = (options or {}).get("shadow_eval")
        if isinstance(value, Mapping):
            return bool(value.get("enabled", True))
        if isinstance(value, str):
            return value.strip().casefold() in {"1", "true", "yes", "on", "force", "explicit"}
        if value is True:
            return True
        if (options or {}).get("shadow_eval_requested") is True:
            return True
        if (options or {}).get("ab_test") or (options or {}).get("ab_eval"):
            return True
        return False

    def should_evaluate(
        self,
        *,
        tenant_id: str,
        user_id: str,
        task_id: str,
        trace_id: str = "",
        options: Mapping[str, Any] | None = None,
    ) -> tuple[bool, str, float | None]:
        if not bool(getattr(self.settings, "shadow_eval_enabled", False)):
            return False, "disabled", None
        bucket = self.sample_bucket(tenant_id, user_id, task_id, trace_id)
        if self._explicit_marker(options):
            return True, "explicit", bucket
        try:
            rate = max(
                0.0,
                min(
                    1.0,
                    float(getattr(self.settings, "shadow_eval_sample_rate", 0.0) or 0.0),
                ),
            )
        except (TypeError, ValueError):
            rate = 0.0
        if rate <= 0.0:
            return False, "sample_rate_zero", bucket
        if bucket < rate:
            return True, "sampled", bucket
        return False, "not_sampled", bucket

    def record(
        self,
        *,
        tenant_id: str,
        task_id: str,
        task_type: str = "generation",
        trace_id: str | None = None,
        reason: str = "sampled",
        sample_bucket: float | None = None,
        primary_decision: str | None = None,
        shadow_decision: str | None = None,
        shadow_score: float | None = None,
        primary_harness_version: str | None = None,
        candidate_harness_version: str | None = None,
        primary_model: str | None = None,
        candidate_model: str | None = None,
        result: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        record_id = new_id("shadow")
        now = iso_now()
        result_data = dict(result or {})
        self.db.execute(
            """
            INSERT INTO shadow_eval_record
              (id, tenant_id, task_id, task_type, trace_id, reason,
               sample_bucket, primary_decision, shadow_decision, shadow_score,
               primary_harness_version, candidate_harness_version,
               primary_model, candidate_model, result_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id,
                tenant_id,
                task_id,
                task_type,
                trace_id,
                reason,
                sample_bucket,
                primary_decision,
                shadow_decision,
                shadow_score,
                primary_harness_version,
                candidate_harness_version,
                primary_model,
                candidate_model,
                json.dumps(result_data, ensure_ascii=False, default=str),
                now,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "shadow.eval.recorded",
                    tenant_id=tenant_id,
                    user_id="shadow-eval",
                    trace_id=str(trace_id or record_id),
                    resource_type="shadow_eval_record",
                    resource_id=record_id,
                    status="ok",
                    detail={
                        "record_id": record_id,
                        "task_id": task_id,
                        "reason": reason,
                        "primary_decision": primary_decision,
                        "shadow_decision": shadow_decision,
                        "primary_harness_version": primary_harness_version,
                        "candidate_harness_version": candidate_harness_version,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("shadow.eval.recorded", reason=reason)
            except Exception:
                pass
        if self.event_bus is not None:
            try:
                self.event_bus.publish(
                    "shadow.eval.recorded",
                    tenant_id=tenant_id,
                    task_id=task_id,
                    trace_id=trace_id,
                    payload={
                        "record_id": record_id,
                        "reason": reason,
                        "primary_decision": primary_decision,
                        "shadow_decision": shadow_decision,
                        "shadow_score": shadow_score,
                        "candidate_harness_version": candidate_harness_version,
                        "candidate_model": candidate_model,
                    },
                    source="shadow-eval",
                )
            except Exception:
                pass
        return {
            "id": record_id,
            "record_id": record_id,
            "tenant_id": tenant_id,
            "task_id": task_id,
            "task_type": task_type,
            "trace_id": trace_id,
            "reason": reason,
            "sample_bucket": sample_bucket,
            "primary_decision": primary_decision,
            "shadow_decision": shadow_decision,
            "shadow_score": shadow_score,
            "primary_harness_version": primary_harness_version,
            "candidate_harness_version": candidate_harness_version,
            "primary_model": primary_model,
            "candidate_model": candidate_model,
            "result": result_data,
            "created_at": now,
        }

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        try:
            result = json.loads(row.get("result_json") or "{}")
        except (TypeError, ValueError):
            result = {}
        return {
            "id": row["id"],
            "record_id": row["id"],
            "tenant_id": row["tenant_id"],
            "task_id": row["task_id"],
            "task_type": row.get("task_type"),
            "trace_id": row.get("trace_id"),
            "reason": row.get("reason"),
            "sample_bucket": row.get("sample_bucket"),
            "primary_decision": row.get("primary_decision"),
            "shadow_decision": row.get("shadow_decision"),
            "shadow_score": row.get("shadow_score"),
            "primary_harness_version": row.get("primary_harness_version"),
            "candidate_harness_version": row.get("candidate_harness_version"),
            "primary_model": row.get("primary_model"),
            "candidate_model": row.get("candidate_model"),
            "result": result if isinstance(result, dict) else {},
            "created_at": row.get("created_at"),
        }

    def list(
        self,
        tenant_id: str = "tenant_demo",
        *,
        task_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if task_id:
            conditions.append("task_id = ?")
            params.append(task_id)
        rows = self.db.fetchall(
            "SELECT * FROM shadow_eval_record WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [self._public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def metrics_summary(self) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM shadow_eval_record"
        ) or {}
        return {"records": int(row.get("total") or 0)}


__all__ = ["ShadowEvalService"]
