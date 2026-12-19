"""V3-4 offline evaluation persistence, run lookup and baseline/candidate compare."""

from __future__ import annotations

import json
from typing import Any, Mapping

from app.domain.errors import NotFoundError
from app.domain.ids import iso_now, new_id, sha256_text
from app.capabilities.governance.eval.offline import load_offline_dataset


def _json(value: Any, default: Any) -> Any:
    if isinstance(value, type(default)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class OfflineEvalService:
    def __init__(
        self,
        db: Any,
        evaluator: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
        calibration_service: Any | None = None,
        event_bus: Any | None = None,
    ) -> None:
        self.db = db
        self.evaluator = evaluator
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.calibration_service = calibration_service
        self.event_bus = event_bus

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "run_id": row["id"],
            "tenant_id": row["tenant_id"],
            "status": row["status"],
            "requested_backend": row["requested_backend"],
            "backend": row["backend"],
            "degraded": bool(row["degraded"]),
            "degradation_reason": row.get("degradation_reason"),
            "pipeline_version": row.get("pipeline_version"),
            "harness_version": row.get("harness_version"),
            "model_version": row.get("model_version"),
            "prompt_template_version": row.get("prompt_template_version"),
            "quality_gate_version": row.get("quality_gate_version"),
            "threshold_config": _json(row.get("threshold_config_json"), {}),
            "dataset_path": row.get("dataset_path"),
            "dataset_hash": row.get("dataset_hash"),
            "case_count": int(row.get("case_count") or 0),
            "metrics": _json(row.get("metrics_json"), {}),
            "details": _json(row.get("details_json"), []),
            "created_at": row.get("created_at"),
        }

    def _active_thresholds(self, tenant_id: str) -> dict[str, Any]:
        thresholds = {
            "semantic_dedup_duplicate_threshold": float(
                getattr(self.settings, "semantic_dedup_duplicate_threshold", 0.92)
            ),
            "semantic_dedup_suspect_threshold": float(
                getattr(self.settings, "semantic_dedup_suspect_threshold", 0.78)
            ),
            "quality_pass_threshold": 0.8,
            "quality_suspect_threshold": 0.65,
        }
        if self.calibration_service is not None:
            try:
                active = self.calibration_service.active_config(tenant_id)
            except Exception:
                active = {}
            for key, value in (active or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    thresholds[key] = float(value)
        return thresholds

    def run(
        self,
        *,
        tenant_id: str = "tenant_demo",
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        data = dict(payload or {})
        dataset_path = data.get("dataset_path") or getattr(
            self.settings, "offline_eval_dataset_path", None
        )
        cases, used_path, dataset_reason = load_offline_dataset(
            dataset_path, data.get("cases")
        )
        threshold_config = data.get("threshold_config")
        if not isinstance(threshold_config, Mapping):
            threshold_config = self._active_thresholds(tenant_id)
        else:
            threshold_config = dict(threshold_config)
        config = {
            "pipeline_version": data.get("pipeline_version"),
            "harness_version": data.get("harness_version"),
            "model_version": data.get("model_version"),
            "prompt_template_version": data.get("prompt_template_version"),
            "quality_gate_version": data.get("quality_gate_version"),
            "threshold_config": threshold_config,
            "backend": data.get("backend"),
        }
        result = self.evaluator.evaluate(cases, config)
        degraded = bool(result.get("degraded")) or bool(dataset_reason)
        reasons = [
            reason
            for reason in (
                result.get("degradation_reason"),
                dataset_reason,
            )
            if reason
        ]
        degradation_reason = ";".join(reasons) if reasons else None
        metrics = dict(result.get("metrics") or {})
        details = list(result.get("details") or [])
        run_id = new_id("evalrun")
        created_at = iso_now()
        dataset_hash = sha256_text(
            json.dumps(cases, ensure_ascii=False, sort_keys=True, default=str)
        )
        requested_backend = str(
            result.get("requested_backend")
            or data.get("backend")
            or getattr(self.settings, "offline_eval_backend", "mock")
        )
        backend = str(result.get("backend") or "mock")
        self.db.execute(
            """
            INSERT INTO offline_eval_run
              (id, tenant_id, status, requested_backend, backend, degraded,
               degradation_reason, pipeline_version, harness_version,
               model_version, prompt_template_version, quality_gate_version,
               threshold_config_json, dataset_path, dataset_hash, case_count,
               metrics_json, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                tenant_id,
                "succeeded",
                requested_backend,
                backend,
                1 if degraded else 0,
                degradation_reason,
                data.get("pipeline_version"),
                data.get("harness_version"),
                data.get("model_version"),
                data.get("prompt_template_version"),
                data.get("quality_gate_version"),
                json.dumps(dict(threshold_config), ensure_ascii=False, default=str),
                used_path,
                dataset_hash,
                len(cases),
                json.dumps(metrics, ensure_ascii=False, default=str),
                json.dumps(details, ensure_ascii=False, default=str),
                created_at,
            ),
        )
        for detail in details:
            case_id = str(detail.get("case_id") or "")
            source_case = next(
                (
                    case
                    for case in cases
                    if str(case.get("id") or case.get("case_id") or "")
                    == case_id
                ),
                {},
            )
            self.db.execute(
                """
                INSERT INTO offline_eval_sample
                  (id, tenant_id, run_id, case_id, task_id, source_type,
                   input_json, expected_json, actual_json, label, label_source,
                   reviewer, created_at)
                VALUES (?, ?, ?, ?, NULL, 'offline_eval', ?, ?, ?, NULL, NULL, NULL, ?)
                """,
                (
                    new_id("evalsample"),
                    tenant_id,
                    run_id,
                    case_id,
                    json.dumps(
                        {
                            "prompt_schema": source_case.get("prompt_schema")
                            or source_case.get("schema")
                            or {},
                            "content": source_case.get("content")
                            or source_case.get("response")
                            or "",
                        },
                        ensure_ascii=False,
                        default=str,
                    ),
                    json.dumps(
                        {"decision": source_case.get("expected_decision")},
                        ensure_ascii=False,
                        default=str,
                    ),
                    json.dumps(detail, ensure_ascii=False, default=str),
                    created_at,
                ),
            )
        if self.audit is not None:
            try:
                self.audit.log(
                    "eval.offline.run",
                    tenant_id=tenant_id,
                    user_id="offline-eval",
                    trace_id=run_id,
                    resource_type="offline_eval_run",
                    resource_id=run_id,
                    status="warning" if degraded else "ok",
                    detail={
                        "run_id": run_id,
                        "requested_backend": requested_backend,
                        "backend": backend,
                        "degraded": degraded,
                        "degradation_reason": degradation_reason,
                        "case_count": len(cases),
                        "pipeline_version": data.get("pipeline_version"),
                        "harness_version": data.get("harness_version"),
                        "model_version": data.get("model_version"),
                    },
                )
            except Exception:
                pass
        if self.metrics is not None:
            try:
                self.metrics.incr("eval.offline.runs", backend=backend)
                self.metrics.incr("eval.offline.cases", count=len(cases))
                if degraded:
                    self.metrics.incr("eval.offline.degraded")
            except Exception:
                pass
        row = self.db.fetchone(
            "SELECT * FROM offline_eval_run WHERE id = ?", (run_id,)
        )
        public = self._public(row or {})
        if self.event_bus is not None:
            try:
                self.event_bus.publish(
                    "eval.offline.completed",
                    tenant_id=tenant_id,
                    user_id="offline-eval",
                    trace_id=run_id,
                    payload={
                        "run_id": run_id,
                        "backend": backend,
                        "degraded": degraded,
                        "case_count": len(cases),
                        "pass_rate": metrics.get("pass_rate"),
                        "suspect_rate": metrics.get("suspect_rate"),
                        "fail_rate": metrics.get("fail_rate"),
                        "avg_quality_score": metrics.get("avg_quality_score"),
                    },
                    source="offline-eval",
                )
            except Exception:
                pass
        if (
            self.calibration_service is not None
            and bool(getattr(self.settings, "threshold_calibration_enabled", False))
        ):
            try:
                suggestion = self.calibration_service.generate_suggestions(
                    tenant_id, run_id=run_id
                )
                public["calibration_suggestion"] = suggestion
            except Exception:
                pass
        return public

    def get(
        self, run_id: str, *, tenant_id: str | None = None
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT * FROM offline_eval_run WHERE id = ?", (run_id,)
        )
        if not row:
            raise NotFoundError(
                "offline evaluation run not found", details={"run_id": run_id}
            )
        if tenant_id is not None and row.get("tenant_id") != tenant_id:
            raise NotFoundError(
                "offline evaluation run not found", details={"run_id": run_id}
            )
        return self._public(row)

    def list(
        self, tenant_id: str = "tenant_demo", *, limit: int = 50
    ) -> dict[str, Any]:
        rows = self.db.fetchall(
            "SELECT * FROM offline_eval_run WHERE tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (tenant_id, max(1, min(int(limit or 50), 200))),
        )
        items = [self._public(row) for row in rows]
        return {"tenant_id": tenant_id, "count": len(items), "items": items}

    def compare(
        self,
        baseline_run_id: str,
        candidate_run_id: str,
        *,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        baseline = self.get(baseline_run_id, tenant_id=tenant_id)
        candidate = self.get(candidate_run_id, tenant_id=tenant_id)
        base_metrics = baseline["metrics"]
        cand_metrics = candidate["metrics"]
        metric_names = [
            "pass_rate",
            "suspect_rate",
            "fail_rate",
            "quality_pass_rate",
            "quality_suspect_rate",
            "quality_fail_rate",
            "avg_quality_score",
            "cross_modal_consistency_avg",
            "dedup_hit_rate",
            "dedup_false_positive_rate",
            "avg_latency_ms",
            "cost_placeholder",
        ]
        higher_is_better = {
            "pass_rate",
            "quality_pass_rate",
            "avg_quality_score",
            "cross_modal_consistency_avg",
            "dedup_hit_rate",
        }
        higher_is_worse = {
            "fail_rate",
            "quality_fail_rate",
            "suspect_rate",
            "dedup_false_positive_rate",
            "avg_latency_ms",
            "cost_placeholder",
        }
        deltas: dict[str, dict[str, float]] = {}
        regressions: list[dict[str, Any]] = []
        improvements: list[dict[str, Any]] = []
        for name in metric_names:
            if name not in base_metrics and name not in cand_metrics:
                continue
            base_value = _as_float(base_metrics.get(name))
            cand_value = _as_float(cand_metrics.get(name))
            delta = round(cand_value - base_value, 6)
            deltas[name] = {
                "baseline": round(base_value, 6),
                "candidate": round(cand_value, 6),
                "delta": delta,
            }
            worse = False
            better = False
            if name in higher_is_worse and delta > 0.0001:
                worse = True
            elif name in higher_is_better and delta < -0.0001:
                worse = True
            elif name == "suspect_rate" and delta > 0.0001:
                worse = True
            if worse:
                regressions.append(
                    {
                        "metric": name,
                        "baseline": round(base_value, 6),
                        "candidate": round(cand_value, 6),
                        "delta": delta,
                    }
                )
            if name in higher_is_better and delta > 0.0001:
                better = True
            elif name in higher_is_worse and delta < -0.0001:
                better = True
            if better:
                improvements.append(
                    {
                        "metric": name,
                        "baseline": round(base_value, 6),
                        "candidate": round(cand_value, 6),
                        "delta": delta,
                    }
                )
        base_modes = base_metrics.get("failure_modes") or {}
        cand_modes = cand_metrics.get("failure_modes") or {}
        mode_deltas = {
            mode: int(cand_modes.get(mode, 0)) - int(base_modes.get(mode, 0))
            for mode in sorted(set(base_modes) | set(cand_modes))
            if int(cand_modes.get(mode, 0)) != int(base_modes.get(mode, 0))
        }
        version_fields = (
            "pipeline_version",
            "harness_version",
            "model_version",
            "prompt_template_version",
            "quality_gate_version",
            "threshold_config",
        )
        changed_versions = {
            field: {"baseline": baseline.get(field), "candidate": candidate.get(field)}
            for field in version_fields
            if baseline.get(field) != candidate.get(field)
        }
        return {
            "baseline_run_id": baseline_run_id,
            "candidate_run_id": candidate_run_id,
            "baseline": {
                "run_id": baseline_run_id,
                "degraded": baseline["degraded"],
                "backend": baseline["backend"],
                "metrics": base_metrics,
                "versions": {field: baseline.get(field) for field in version_fields if field != "threshold_config"},
                "threshold_config": baseline.get("threshold_config"),
            },
            "candidate": {
                "run_id": candidate_run_id,
                "degraded": candidate["degraded"],
                "backend": candidate["backend"],
                "metrics": cand_metrics,
                "versions": {field: candidate.get(field) for field in version_fields if field != "threshold_config"},
                "threshold_config": candidate.get("threshold_config"),
            },
            "metric_deltas": deltas,
            "metrics": deltas,
            "failure_mode_deltas": mode_deltas,
            "regressions": regressions,
            "improvements": improvements,
            "regressed": bool(regressions),
            "changed_versions": changed_versions,
            "baseline_degraded": baseline["degraded"],
            "candidate_degraded": candidate["degraded"],
        }

    def metrics_summary(self) -> dict[str, Any]:
        runs = self.db.fetchone(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN degraded = 1 THEN 1 ELSE 0 END), 0) AS degraded "
            "FROM offline_eval_run"
        ) or {}
        samples = self.db.fetchone(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN label IS NOT NULL THEN 1 ELSE 0 END), 0) AS labeled "
            "FROM offline_eval_sample"
        ) or {}
        return {
            "runs": int(runs.get("total") or 0),
            "degraded_runs": int(runs.get("degraded") or 0),
            "samples": int(samples.get("total") or 0),
            "labeled_samples": int(samples.get("labeled") or 0),
        }


__all__ = ["OfflineEvalService"]
