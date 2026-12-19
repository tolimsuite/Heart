"""V3-4 threshold calibration suggestions and explicit activation."""

from __future__ import annotations

import json
from typing import Any, Mapping

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ids import iso_now, new_id


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, type(default)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


class CalibrationService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        failure_mode_library: Any | None = None,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.failure_mode_library = failure_mode_library
        self.audit = audit
        self.metrics = metrics

    def active_config(self, tenant_id: str) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT config_json FROM threshold_config "
            "WHERE tenant_id = ? AND status = 'active' "
            "ORDER BY created_at DESC LIMIT 1",
            (tenant_id,),
        )
        return _json((row or {}).get("config_json"), {})

    def _baseline(self, tenant_id: str) -> dict[str, Any]:
        active = self.active_config(tenant_id)
        baseline = {
            "semantic_dedup_duplicate_threshold": float(
                active.get(
                    "semantic_dedup_duplicate_threshold",
                    getattr(self.settings, "semantic_dedup_duplicate_threshold", 0.92),
                )
            ),
            "semantic_dedup_suspect_threshold": float(
                active.get(
                    "semantic_dedup_suspect_threshold",
                    getattr(self.settings, "semantic_dedup_suspect_threshold", 0.78),
                )
            ),
            "quality_pass_threshold": float(active.get("quality_pass_threshold", 0.8)),
            "quality_suspect_threshold": float(
                active.get("quality_suspect_threshold", 0.65)
            ),
            "failure_mode_weights": (
                dict(active.get("failure_mode_weights") or {})
                if isinstance(active.get("failure_mode_weights"), Mapping)
                else {}
            ),
        }
        return baseline

    def _sample_count(self, tenant_id: str, run_id: str | None = None) -> int:
        total = 0
        if run_id:
            row = self.db.fetchone(
                "SELECT COUNT(*) AS total FROM offline_eval_sample "
                "WHERE tenant_id = ? AND run_id = ?",
                (tenant_id, run_id),
            )
            total += int((row or {}).get("total") or 0)
        else:
            row = self.db.fetchone(
                "SELECT COUNT(*) AS total FROM offline_eval_sample WHERE tenant_id = ?",
                (tenant_id,),
            )
            total += int((row or {}).get("total") or 0)
        row = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM human_review_action WHERE tenant_id = ?",
            (tenant_id,),
        )
        total += int((row or {}).get("total") or 0)
        row = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM dedup_relation "
            "WHERE tenant_id = ? AND reviewed_decision IS NOT NULL",
            (tenant_id,),
        )
        total += int((row or {}).get("total") or 0)
        return total

    def _failure_mode_weights(self, tenant_id: str, run_id: str | None = None) -> dict[str, float]:
        rows = self.db.fetchall(
            "SELECT failure_mode, hit_count FROM failure_mode_stat WHERE tenant_id = ?",
            (tenant_id,),
        )
        counts = {
            str(row["failure_mode"]): int(row.get("hit_count") or 0)
            for row in rows
        }
        if not counts:
            run_row = None
            if run_id:
                run_row = self.db.fetchone(
                    "SELECT metrics_json FROM offline_eval_run WHERE id = ? AND tenant_id = ?",
                    (run_id, tenant_id),
                )
            if run_row is None:
                run_row = self.db.fetchone(
                    "SELECT metrics_json FROM offline_eval_run WHERE tenant_id = ? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (tenant_id,),
                )
            metrics = _json((run_row or {}).get("metrics_json"), {})
            distribution = metrics.get("failure_modes") or {}
            if isinstance(distribution, Mapping):
                counts = {
                    str(key): int(value)
                    for key, value in distribution.items()
                    if isinstance(value, (int, float))
                }
        total = sum(counts.values())
        if total <= 0:
            return {}
        return {
            mode: round(count / total, 4)
            for mode, count in sorted(counts.items())
            if count > 0
        }

    def _suggest_dedup_thresholds(
        self, tenant_id: str, baseline: dict[str, Any]
    ) -> tuple[float, float, dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT similarity, reviewed_decision FROM dedup_relation "
            "WHERE tenant_id = ? AND reviewed_decision IS NOT NULL "
            "AND similarity IS NOT NULL",
            (tenant_id,),
        )
        duplicate_scores: list[float] = []
        keep_scores: list[float] = []
        for row in rows:
            decision = str(row.get("reviewed_decision") or "").casefold()
            try:
                similarity = float(row.get("similarity"))
            except (TypeError, ValueError):
                continue
            if decision in {"duplicate", "fail"}:
                duplicate_scores.append(similarity)
            elif decision in {"keep", "unique", "pass"}:
                keep_scores.append(similarity)
        base_dup = float(baseline["semantic_dedup_duplicate_threshold"])
        base_suspect = float(baseline["semantic_dedup_suspect_threshold"])
        suggested_dup = base_dup
        suggested_suspect = base_suspect
        evidence: dict[str, Any] = {
            "reviewed_relation_count": len(rows),
            "duplicate_label_count": len(duplicate_scores),
            "keep_label_count": len(keep_scores),
        }
        if duplicate_scores and keep_scores:
            low = max(keep_scores)
            high = min(duplicate_scores)
            if high > low:
                midpoint = (low + high) / 2.0
                suggested_dup = _clamp(
                    min(max(midpoint, base_dup - 0.1), base_dup + 0.1)
                )
                gap = max(0.05, base_dup - base_suspect)
                suggested_suspect = _clamp(
                    min(
                        max(suggested_dup - gap, base_suspect - 0.1),
                        base_suspect + 0.1,
                    )
                )
                evidence["separating_midpoint"] = round(midpoint, 4)
        return (
            round(suggested_dup, 4),
            round(suggested_suspect, 4),
            evidence,
        )

    def _suggest_quality_thresholds(
        self, tenant_id: str, baseline: dict[str, Any]
    ) -> tuple[float, float, dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT actual_json, label FROM offline_eval_sample "
            "WHERE tenant_id = ? AND label IS NOT NULL",
            (tenant_id,),
        )
        pass_scores: list[float] = []
        fail_scores: list[float] = []
        for row in rows:
            label = str(row.get("label") or "").casefold()
            actual = _json(row.get("actual_json"), {})
            try:
                score = float(actual.get("quality_score"))
            except (TypeError, ValueError):
                continue
            if label in {"pass", "keep", "adopt", "adopted"}:
                pass_scores.append(score)
            elif label in {"fail", "reject", "rejected"}:
                fail_scores.append(score)
        base_pass = float(baseline["quality_pass_threshold"])
        base_suspect = float(baseline["quality_suspect_threshold"])
        suggested_pass = base_pass
        suggested_suspect = base_suspect
        evidence = {
            "labeled_sample_count": len(rows),
            "pass_label_count": len(pass_scores),
            "fail_label_count": len(fail_scores),
        }
        if pass_scores:
            suggested_pass = _clamp(
                min(max(min(pass_scores), base_pass - 0.1), base_pass + 0.1),
                0.5,
                0.99,
            )
        if pass_scores and fail_scores:
            low = max(fail_scores)
            high = min(pass_scores)
            if high > low:
                midpoint = (low + high) / 2.0
                suggested_suspect = _clamp(
                    min(
                        max(midpoint, base_suspect - 0.1),
                        base_suspect + 0.1,
                    ),
                    0.3,
                    suggested_pass,
                )
                evidence["separating_midpoint"] = round(midpoint, 4)
        return (
            round(suggested_pass, 4),
            round(suggested_suspect, 4),
            evidence,
        )

    def generate_suggestions(
        self, tenant_id: str = "tenant_demo", *, run_id: str | None = None
    ) -> dict[str, Any]:
        if not bool(getattr(self.settings, "threshold_calibration_enabled", False)):
            return {
                "enabled": False,
                "generated": None,
                "message": "threshold_calibration_disabled",
            }
        baseline = self._baseline(tenant_id)
        suggested = dict(baseline)
        dup, suspect, dedup_evidence = self._suggest_dedup_thresholds(
            tenant_id, baseline
        )
        suggested["semantic_dedup_duplicate_threshold"] = dup
        suggested["semantic_dedup_suspect_threshold"] = suspect
        qpass, qsuspect, quality_evidence = self._suggest_quality_thresholds(
            tenant_id, baseline
        )
        suggested["quality_pass_threshold"] = qpass
        suggested["quality_suspect_threshold"] = qsuspect
        weights = self._failure_mode_weights(tenant_id, run_id)
        if weights:
            suggested["failure_mode_weights"] = weights
        changes = []
        for key in (
            "semantic_dedup_duplicate_threshold",
            "semantic_dedup_suspect_threshold",
            "quality_pass_threshold",
            "quality_suspect_threshold",
        ):
            base_value = baseline[key]
            new_value = suggested[key]
            if abs(float(new_value) - float(base_value)) > 1e-9:
                changes.append(
                    {
                        "parameter": key,
                        "baseline": base_value,
                        "suggested": new_value,
                        "delta": round(float(new_value) - float(base_value), 4),
                    }
                )
        sample_count = self._sample_count(tenant_id, run_id)
        expected_impact = {
            "summary": (
                f"基于 {sample_count} 个样本（离线评测/人工复核）生成阈值建议；"
                "需显式 apply 后生效，不自动修改生产阈值"
            ),
            "sample_count": sample_count,
            "changes": changes,
            "dedup_evidence": dedup_evidence,
            "quality_evidence": quality_evidence,
            "confidence": (
                "medium"
                if dedup_evidence.get("reviewed_relation_count", 0) >= 2
                or quality_evidence.get("labeled_sample_count", 0) >= 2
                else "low"
            ),
            "calibration_enabled": True,
            "auto_applied": False,
        }
        calibration_id = new_id("calib")
        now = iso_now()
        self.db.execute(
            """
            INSERT INTO threshold_calibration
              (id, tenant_id, status, sample_count, baseline_json,
               suggested_json, expected_impact_json, applied_json, applied_at,
               applied_by, created_at)
            VALUES (?, ?, 'suggested', ?, ?, ?, ?, '{}', NULL, NULL, ?)
            """,
            (
                calibration_id,
                tenant_id,
                sample_count,
                json.dumps(baseline, ensure_ascii=False, default=str),
                json.dumps(suggested, ensure_ascii=False, default=str),
                json.dumps(expected_impact, ensure_ascii=False, default=str),
                now,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "calibration.suggested",
                    tenant_id=tenant_id,
                    user_id="calibration",
                    trace_id=calibration_id,
                    resource_type="threshold_calibration",
                    resource_id=calibration_id,
                    status="ok",
                    detail={
                        "calibration_id": calibration_id,
                        "sample_count": sample_count,
                        "changed_parameters": [item["parameter"] for item in changes],
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("calibration.suggested")
            except Exception:
                pass
        return {
            "enabled": True,
            "generated": {
                "calibration_id": calibration_id,
                "id": calibration_id,
                "tenant_id": tenant_id,
                "status": "suggested",
                "sample_count": sample_count,
                "baseline": baseline,
                "suggested": suggested,
                "expected_impact": expected_impact,
                "created_at": now,
            },
        }

    def _public(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "calibration_id": row["id"],
            "tenant_id": row["tenant_id"],
            "status": row["status"],
            "sample_count": int(row.get("sample_count") or 0),
            "baseline": _json(row.get("baseline_json"), {}),
            "suggested": _json(row.get("suggested_json"), {}),
            "expected_impact": _json(row.get("expected_impact_json"), {}),
            "applied": _json(row.get("applied_json"), {}),
            "applied_at": row.get("applied_at"),
            "applied_by": row.get("applied_by"),
            "created_at": row.get("created_at"),
        }

    def list_suggestions(
        self, tenant_id: str = "tenant_demo", *, limit: int = 50
    ) -> dict[str, Any]:
        rows = self.db.fetchall(
            "SELECT * FROM threshold_calibration WHERE tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (tenant_id, max(1, min(int(limit or 50), 200))),
        )
        items = [self._public(row) for row in rows]
        stats = self.db.fetchall(
            "SELECT failure_mode, retry_action, hit_count, updated_at "
            "FROM failure_mode_stat WHERE tenant_id = ? ORDER BY hit_count DESC",
            (tenant_id,),
        )
        return {
            "enabled": bool(
                getattr(self.settings, "threshold_calibration_enabled", False)
            ),
            "tenant_id": tenant_id,
            "count": len(items),
            "items": items,
            "latest": items[0] if items else None,
            "active_config": self.active_config(tenant_id),
            "failure_mode_stats": [
                {
                    "failure_mode": row["failure_mode"],
                    "retry_action": row.get("retry_action"),
                    "hit_count": int(row.get("hit_count") or 0),
                    "updated_at": row.get("updated_at"),
                }
                for row in stats
            ],
            "threshold_calibration_enabled": bool(
                getattr(self.settings, "threshold_calibration_enabled", False)
            ),
        }

    def apply(
        self,
        calibration_id: str,
        *,
        tenant_id: str | None = None,
        reviewer: str = "human_reviewer",
        parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM threshold_calibration WHERE id = ?", (calibration_id,)
        )
        if not row:
            raise NotFoundError(
                "calibration suggestion not found",
                details={"calibration_id": calibration_id},
            )
        if tenant_id is not None and row.get("tenant_id") != tenant_id:
            raise NotFoundError(
                "calibration suggestion not found",
                details={"calibration_id": calibration_id},
            )
        suggested = _json(row.get("suggested_json"), {})
        if parameters:
            allowed = set(parameters)
            suggested = {
                key: value for key, value in suggested.items() if key in allowed
            }
        if not suggested:
            raise ValidationError(
                "calibration has no suggested thresholds to apply"
            )
        owner = str(row.get("tenant_id") or "tenant_demo")
        now = iso_now()
        previous = self.active_config(owner)
        merged = dict(previous)
        merged.update(suggested)
        self.db.execute(
            "UPDATE threshold_config SET status = 'superseded', updated_at = ? "
            "WHERE tenant_id = ? AND status = 'active'",
            (now, owner),
        )
        config_id = new_id("threshold_config")
        self.db.execute(
            """
            INSERT INTO threshold_config
              (id, tenant_id, config_json, source_calibration_id, status,
               applied_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                config_id,
                owner,
                json.dumps(merged, ensure_ascii=False, default=str),
                calibration_id,
                reviewer,
                now,
                now,
            ),
        )
        self.db.execute(
            """
            UPDATE threshold_calibration
               SET status = 'applied', applied_json = ?, applied_at = ?,
                   applied_by = ?
             WHERE id = ?
            """,
            (
                json.dumps(suggested, ensure_ascii=False, default=str),
                now,
                reviewer,
                calibration_id,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "calibration.applied",
                    tenant_id=owner,
                    user_id=reviewer,
                    trace_id=calibration_id,
                    resource_type="threshold_calibration",
                    resource_id=calibration_id,
                    status="ok",
                    detail={
                        "calibration_id": calibration_id,
                        "config_id": config_id,
                        "parameters": sorted(suggested.keys()),
                        "reviewer": reviewer,
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("calibration.applied")
            except Exception:
                pass
        updated = self.db.fetchone(
            "SELECT * FROM threshold_calibration WHERE id = ?", (calibration_id,)
        )
        public = self._public(updated or row)
        public["active_config"] = merged
        public["config_id"] = config_id
        public["applied_by"] = reviewer
        return public

    def metrics_summary(self) -> dict[str, Any]:
        suggested = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM threshold_calibration WHERE status = 'suggested'"
        ) or {}
        applied = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM threshold_calibration WHERE status = 'applied'"
        ) or {}
        active = self.db.fetchone(
            "SELECT COUNT(*) AS total FROM threshold_config WHERE status = 'active'"
        ) or {}
        return {
            "suggestions": int(suggested.get("total") or 0),
            "applied": int(applied.get("total") or 0),
            "active_configs": int(active.get("total") or 0),
        }


__all__ = ["CalibrationService"]
