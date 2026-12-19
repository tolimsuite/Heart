"""V3-4 offline regression evaluator with local rule/mock fallback."""

from __future__ import annotations

import importlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from app.capabilities.media.quality.gate import QualityGate
from app.domain.ports.offline_eval import OfflineRegressionEvaluator

VLMEVAL_MODULES: tuple[str, ...] = ("vlmeval", "vlmevalkit", "VLMEvalKit")


def has_vlmeval_dependency() -> str | None:
    for name in VLMEVAL_MODULES:
        try:
            if importlib.util.find_spec(name) is not None:
                return name
        except (ImportError, ValueError):
            continue
    return None


def builtin_offline_cases() -> list[dict[str, Any]]:
    """Small deterministic local dataset when no dataset path is configured."""

    base_schema = {
        "subject": "雨夜上海街头的红色风衣女孩",
        "scene": "雨夜上海街头",
        "action": "撑伞走过霓虹灯",
        "camera": "中景跟拍",
        "style": "电影感霓虹",
        "lighting": "雨夜反光",
        "duration_ms": 5000,
        "aspect_ratio": "16:9",
        "negative_constraints": ["违和感", "错位", "音画不同步"],
        "audio": {"enabled": False},
        "subtitles": {"enabled": False},
        "references": [],
    }
    return [
        {
            "id": "builtin_pass_1",
            "prompt_schema": dict(base_schema),
            "content": "雨夜上海街头，红色风衣女孩撑伞走过霓虹灯，画面稳定连贯。",
            "provider_metadata": {},
            "expected_decision": "pass",
            "dedup": {"expected": "unique", "predicted": "unique"},
            "latency_ms": 12.0,
        },
        {
            "id": "builtin_pass_2",
            "prompt_schema": dict(base_schema),
            "content": "镜头中女孩在雨夜街头缓步前行，霓虹光影与风衣细节保持连续。",
            "provider_metadata": {},
            "expected_decision": "pass",
            "dedup": {"expected": "duplicate", "predicted": "duplicate"},
            "latency_ms": 10.0,
        },
        {
            "id": "builtin_suspect",
            "prompt_schema": dict(base_schema),
            "content": "雨夜上海街头，红色风衣女孩撑伞走过霓虹灯，画面有轻微字幕乱码。",
            "provider_metadata": {"forced_failure_modes": ["字幕乱码"]},
            "expected_decision": "suspect",
            "dedup": {"expected": "duplicate", "predicted": "unique"},
            "latency_ms": 14.0,
        },
        {
            "id": "builtin_fail",
            "prompt_schema": dict(base_schema),
            "content": "模拟失败样例：雨夜上海街头红色风衣女孩。",
            "provider_metadata": {"simulation_mode": "quality_fail"},
            "expected_decision": "fail",
            "dedup": {"expected": "unique", "predicted": "suspected_duplicate"},
            "latency_ms": 16.0,
        },
    ]


def load_offline_dataset(
    path: Path | str | None,
    cases: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """Return (cases, dataset_path, degradation_reason)."""

    if cases:
        return [dict(case) for case in cases], None, None
    if path:
        dataset_path = Path(path)
        try:
            raw = json.loads(dataset_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("cases") or raw.get("items") or []
            if not isinstance(raw, list) or not raw:
                raise ValueError("offline_eval_dataset_empty")
            return [dict(item) for item in raw if isinstance(item, Mapping)], str(dataset_path), None
        except Exception as exc:
            return (
                builtin_offline_cases(),
                str(dataset_path),
                f"offline_eval_dataset_fallback:builtin:{type(exc).__name__}",
            )
    return builtin_offline_cases(), None, None


def _schema_for_case(case: Mapping[str, Any]) -> dict[str, Any]:
    raw = case.get("prompt_schema") or case.get("schema")
    schema = dict(raw) if isinstance(raw, Mapping) else {}
    prompt = str(
        case.get("prompt")
        or case.get("raw_prompt")
        or (case.get("input") or {}).get("prompt")
        or ""
    )
    schema.setdefault("subject", prompt or str(case.get("subject") or "样例主体"))
    schema.setdefault("scene", str(case.get("scene") or "样例场景"))
    schema.setdefault("action", str(case.get("action") or "样例动作"))
    schema.setdefault("camera", str(case.get("camera") or "中景"))
    schema.setdefault("style", str(case.get("style") or "写实风格"))
    schema.setdefault("lighting", str(case.get("lighting") or "自然光"))
    schema.setdefault("duration_ms", int(case.get("duration_ms") or 5000))
    schema.setdefault("aspect_ratio", str(case.get("aspect_ratio") or "16:9"))
    schema.setdefault(
        "negative_constraints", ["违和感", "错位", "音画不同步"]
    )
    schema.setdefault("audio", {"enabled": False})
    schema.setdefault("subtitles", {"enabled": False})
    schema.setdefault("references", [])
    return schema


class LocalOfflineRegressionEvaluator(OfflineRegressionEvaluator):
    """Rule/mock fallback evaluator using the existing QualityGate."""

    def __init__(self, quality_gate: Any | None = None) -> None:
        self.quality_gate = quality_gate or QualityGate()

    def evaluate(
        self,
        cases: Sequence[Mapping[str, Any]],
        config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        config = dict(config or {})
        decision_counts = {"pass": 0, "suspect": 0, "fail": 0}
        failure_modes: dict[str, int] = {}
        cross_scores: list[float] = []
        quality_scores: list[float] = []
        latencies: list[float] = []
        costs: list[float] = []
        dedup_expected_positive = 0
        dedup_hits = 0
        dedup_false_positive = 0
        dedup_labeled = 0
        details: list[dict[str, Any]] = []
        for index, raw_case in enumerate(cases or []):
            case = dict(raw_case or {})
            case_id = str(case.get("id") or case.get("case_id") or f"case_{index + 1}")
            schema = _schema_for_case(case)
            content = str(
                case.get("content")
                or case.get("response")
                or (case.get("provider_response") or {}).get("content")
                or case.get("actual", {}).get("content")
                or ""
            )
            provider_metadata = case.get("provider_metadata") or case.get("metadata") or {}
            metadata = dict(provider_metadata) if isinstance(provider_metadata, Mapping) else {}
            if case.get("simulation_mode"):
                metadata.setdefault("simulation_mode", case.get("simulation_mode"))
            if case.get("quality_metrics") and "quality_metrics" not in metadata:
                metadata["quality_metrics"] = dict(case["quality_metrics"])
            model_version = str(
                config.get("model_version") or case.get("model_version") or "offline-mock"
            )
            response = SimpleNamespace(
                content=content,
                provider="mock",
                model_version=model_version,
                metadata=metadata,
            )
            result = self.quality_gate.evaluate(
                provider_response=response,
                prompt_schema=schema,
                profile=case.get("profile") or {},
                context={"task_id": case_id, "stage": "offline_eval"},
            )
            decision = str(result.decision)
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
            for mode in result.failure_modes:
                failure_modes[mode] = failure_modes.get(mode, 0) + 1
            cross_values = [
                float(value)
                for value in (result.cross_modal_scores or {}).values()
                if isinstance(value, (int, float))
            ]
            cross_avg = (
                round(sum(cross_values) / len(cross_values), 4)
                if cross_values
                else 0.0
            )
            cross_scores.append(cross_avg)
            quality_scores.append(float(result.quality_score or 0.0))
            try:
                latency = float(case.get("latency_ms") or 0.0)
            except (TypeError, ValueError):
                latency = 0.0
            latency = max(0.0, latency)
            try:
                cost = float(case.get("cost_placeholder") or 0.0)
            except (TypeError, ValueError):
                cost = 0.0
            latencies.append(latency)
            costs.append(max(0.0, cost))
            dedup = case.get("dedup") if isinstance(case.get("dedup"), Mapping) else {}
            predicted = dedup.get("predicted")
            expected = dedup.get("expected")
            if predicted is not None and expected is not None:
                dedup_labeled += 1
                predicted_dup = str(predicted) in {"duplicate", "suspected_duplicate"}
                expected_dup = str(expected) in {"duplicate", "suspected_duplicate"}
                if expected_dup:
                    dedup_expected_positive += 1
                    if predicted_dup:
                        dedup_hits += 1
                elif predicted_dup:
                    dedup_false_positive += 1
            details.append(
                {
                    "case_id": case_id,
                    "decision": decision,
                    "quality_score": round(float(result.quality_score or 0.0), 4),
                    "failure_modes": list(result.failure_modes),
                    "cross_modal_consistency": cross_avg,
                    "expected_decision": case.get("expected_decision"),
                    "match": (
                        None
                        if not case.get("expected_decision")
                        else str(case.get("expected_decision")) == decision
                    ),
                    "latency_ms": latency,
                    "cost_placeholder": max(0.0, cost),
                    "dedup": {
                        "expected": expected,
                        "predicted": predicted,
                    },
                }
            )
        total = max(1, sum(decision_counts.values()))
        metrics = {
            "case_count": sum(decision_counts.values()),
            "decision_distribution": decision_counts,
            "pass_rate": round(decision_counts.get("pass", 0) / total, 4),
            "suspect_rate": round(decision_counts.get("suspect", 0) / total, 4),
            "fail_rate": round(decision_counts.get("fail", 0) / total, 4),
            "quality_pass_rate": round(decision_counts.get("pass", 0) / total, 4),
            "quality_suspect_rate": round(decision_counts.get("suspect", 0) / total, 4),
            "quality_fail_rate": round(decision_counts.get("fail", 0) / total, 4),
            "failure_modes": dict(sorted(failure_modes.items())),
            "failure_modes_distribution": dict(sorted(failure_modes.items())),
            "cross_modal_consistency_avg": (
                round(sum(cross_scores) / len(cross_scores), 4)
                if cross_scores
                else 0.0
            ),
            "cross_modal_consistency": (
                round(sum(cross_scores) / len(cross_scores), 4)
                if cross_scores
                else 0.0
            ),
            "avg_quality_score": (
                round(sum(quality_scores) / len(quality_scores), 4)
                if quality_scores
                else 0.0
            ),
            "dedup_hit_rate": (
                round(dedup_hits / dedup_expected_positive, 4)
                if dedup_expected_positive
                else 0.0
            ),
            "dedup_false_positive_rate": (
                round(dedup_false_positive / dedup_labeled, 4)
                if dedup_labeled
                else 0.0
            ),
            "dedup_labeled_count": dedup_labeled,
            "dedup_placeholder": dedup_labeled == 0,
            "avg_latency_ms": (
                round(sum(latencies) / len(latencies), 4) if latencies else 0.0
            ),
            "total_latency_ms": round(sum(latencies), 4),
            "cost_placeholder": round(sum(costs), 6),
        }
        return {
            "metrics": metrics,
            "details": details,
            "backend": "mock",
            "requested_backend": "mock",
            "degraded": False,
            "degradation_reason": None,
        }


class OfflineEvaluatorRuntime(OfflineRegressionEvaluator):
    """Selects mock/local or optional vlmeval/api, with explicit fallback."""

    def __init__(
        self,
        settings: Any,
        *,
        local: OfflineRegressionEvaluator | None = None,
        client: Any | None = None,
    ) -> None:
        self.settings = settings
        self.local = local or LocalOfflineRegressionEvaluator()
        self.client = client

    def _fallback(
        self, result: dict[str, Any], requested: str, reason: str
    ) -> dict[str, Any]:
        output = dict(result)
        output.update(
            {
                "requested_backend": requested,
                "backend": "mock",
                "degraded": True,
                "degradation_reason": reason,
            }
        )
        return output

    def _run_vlmeval(
        self, cases: Sequence[Mapping[str, Any]], config: Mapping[str, Any]
    ) -> dict[str, Any]:
        module_name = has_vlmeval_dependency()
        if not module_name:
            raise LookupError("missing_dependency:vlmeval")
        module = importlib.import_module(module_name)
        function = None
        for name in ("evaluate", "run", "evaluate_cases"):
            candidate = getattr(module, name, None)
            if callable(candidate):
                function = candidate
                break
        if function is None:
            raise LookupError("vlmeval_interface_missing")
        raw = function(cases=list(cases), config=dict(config))
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump()
        if not isinstance(raw, Mapping) or "metrics" not in raw:
            raise LookupError("vlmeval_invalid_response")
        return dict(raw)

    def _run_api(
        self, cases: Sequence[Mapping[str, Any]], config: Mapping[str, Any]
    ) -> dict[str, Any]:
        base_url = getattr(self.settings, "offline_eval_base_url", None)
        api_key = getattr(self.settings, "offline_eval_api_key", None)
        if self.client is None and (not base_url or not api_key):
            raise LookupError("missing_credentials:offline_eval")
        url = (base_url or "http://offline-eval.local").rstrip("/")
        if not url.endswith(("/evaluate", "/eval")):
            url += "/evaluate"
        payload = {
            "model": getattr(self.settings, "offline_eval_model", None)
            or "offline-eval",
            "cases": list(cases),
            "config": dict(config),
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if self.client is not None:
            post = getattr(self.client, "post", None)
            if callable(post):
                response = post(url, json=payload, headers=headers, timeout=3.0)
            else:
                response = self.client.request(
                    "POST", url, json=payload, headers=headers, timeout=3.0
                )
        else:
            import httpx  # lazy optional external call

            with httpx.Client(timeout=3.0) as http:
                response = http.post(url, json=payload, headers=headers)
        status_code = int(getattr(response, "status_code", 200) or 0)
        if status_code >= 400:
            raise RuntimeError(f"offline_eval_http_status:{status_code}")
        data = response.json() if hasattr(response, "json") else response
        if not isinstance(data, Mapping) or "metrics" not in data:
            raise ValueError("offline_eval_api_invalid_response")
        return dict(data)

    def evaluate(
        self,
        cases: Sequence[Mapping[str, Any]],
        config: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        config = dict(config or {})
        requested = str(
            config.get("backend")
            or getattr(self.settings, "offline_eval_backend", "mock")
            or "mock"
        ).strip().casefold()
        if requested in {"", "mock", "local"}:
            result = self.local.evaluate(cases, config)
            result.update(
                requested_backend=requested or "mock",
                backend="mock",
                degraded=False,
                degradation_reason=None,
            )
            return result
        try:
            if requested == "vlmeval":
                result = self._run_vlmeval(cases, config)
            elif requested == "api":
                result = self._run_api(cases, config)
            else:
                raise LookupError(f"unsupported_offline_eval_backend:{requested}")
            result.setdefault("metrics", {})
            result.setdefault("details", [])
            result.update(
                requested_backend=requested,
                backend=requested,
                degraded=False,
                degradation_reason=None,
            )
            return result
        except Exception as exc:
            reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
            if isinstance(exc, LookupError):
                reason = str(exc)
            else:
                reason = f"offline_eval_failed:{type(exc).__name__}"
            result = self.local.evaluate(cases, config)
            return self._fallback(result, requested, reason[:200])


__all__ = [
    "LocalOfflineRegressionEvaluator",
    "OfflineEvaluatorRuntime",
    "builtin_offline_cases",
    "has_vlmeval_dependency",
    "load_offline_dataset",
]
