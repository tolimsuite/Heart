from __future__ import annotations

import threading
import time
from typing import Any, Iterator, Mapping


def _labels_key(labels: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
    if not labels:
        return ()
    return tuple(
        sorted((str(key), str(value)) for key, value in labels.items() if value is not None)
    )


def _format_key(name: str, labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return name
    suffix = ",".join(f"{key}={value}" for key, value in labels)
    return f"{name}|{suffix}"


_SUCCESS_STATUSES = {"succeeded", "succeeded_with_suspect", "partial"}
_FAILURE_STATUSES = {
    "failed",
    "failed_quality_gate",
    "timeout",
    "error",
    "canceled",
}


class MetricsRegistry:
    """Small in-process metrics registry (counters + timings + derived rates).

    V2-4 keeps the implementation dependency-free (no Prometheus/OpenTelemetry
    runtime requirement).  Names are dotted and labels are a plain mapping so
    the snapshot can be exposed from `/metrics` and embedded in `/health`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started_at = time.time()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._timings: dict[
            tuple[str, tuple[tuple[str, str], ...]], dict[str, float]
        ] = {}

    # -- write API -----------------------------------------------------
    def incr(self, name: str, value: float = 1.0, /, **labels: Any) -> None:
        with self._lock:
            key = (name, _labels_key(labels))
            self._counters[key] = self._counters.get(key, 0.0) + float(value)

    def observe(self, name: str, duration_ms: float, /, **labels: Any) -> None:
        sample = max(0.0, float(duration_ms))
        with self._lock:
            key = (name, _labels_key(labels))
            bucket = self._timings.setdefault(
                key, {"count": 0.0, "total_ms": 0.0, "max_ms": 0.0}
            )
            bucket["count"] += 1.0
            bucket["total_ms"] += sample
            if sample > bucket["max_ms"]:
                bucket["max_ms"] = sample

    # -- convenience recorders ----------------------------------------
    def record_task(self, task_type: str, status: str, duration_ms: float) -> None:
        self.incr("task.total", task_type=task_type)
        normalized = (status or "unknown").strip().lower()
        if normalized in _SUCCESS_STATUSES:
            self.incr("task.success", task_type=task_type)
        elif normalized in _FAILURE_STATUSES:
            self.incr("task.failure", task_type=task_type)
        self.observe("task.duration_ms", duration_ms, task_type=task_type)

    def record_quality(self, decision: str, stage: str) -> None:
        self.incr("quality.decision", decision=decision, stage=stage)

    def record_dedup(self, decision: str) -> None:
        self.incr("dedup.decision", decision=decision)

    def record_degradation(self, component: str) -> None:
        self.incr("degradation.total", component=component)

    def record_provider_call(
        self,
        provider: str,
        latency_ms: float,
        *,
        ok: bool = True,
        cost_placeholder: float = 0.0,
    ) -> None:
        self.incr("provider.calls", provider=provider)
        if not ok:
            self.incr("provider.failures", provider=provider)
        self.observe("provider.latency_ms", latency_ms, provider=provider)
        self.incr("provider.cost_placeholder", cost_placeholder, provider=provider)

    def record_safety(
        self, *, blocked: bool, categories: list[str] | None = None
    ) -> None:
        if blocked:
            self.incr("safety.block")
        for category in categories or []:
            self.incr("safety.category", category=category)

    def record_pii(self, types: list[str] | None = None) -> None:
        for pii_type in types or []:
            self.incr("safety.pii", pii_type=pii_type)

    # -- read API ------------------------------------------------------
    @staticmethod
    def _label_dict(labels: tuple[tuple[str, str], ...]) -> dict[str, str]:
        return dict(labels)

    def _matching(
        self, name: str
    ) -> list[tuple[dict[str, str], float]]:
        with self._lock:
            return [
                (dict(labels), value)
                for (metric, labels), value in self._counters.items()
                if metric == name
            ]

    def _total(self, name: str) -> float:
        return round(sum(value for _, value in self._matching(name)), 4)

    def _group(self, name: str, label: str) -> dict[str, float]:
        grouped: dict[str, float] = {}
        for labels, value in self._matching(name):
            key = labels.get(label, "unknown")
            grouped[key] = round(grouped.get(key, 0.0) + value, 4)
        return dict(sorted(grouped.items()))

    def _timing_summary(self, name: str) -> dict[str, float]:
        count = total = maximum = 0.0
        with self._lock:
            for (metric, _), bucket in self._timings.items():
                if metric != name:
                    continue
                count += bucket["count"]
                total += bucket["total_ms"]
                maximum = max(maximum, bucket["max_ms"])
        return {
            "count": int(count),
            "total_ms": round(total, 2),
            "avg_ms": round(total / count, 2) if count else 0.0,
            "max_ms": round(maximum, 2),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = {
                _format_key(name, labels): round(value, 4)
                for (name, labels), value in self._counters.items()
            }
            timings = {
                _format_key(name, labels): {
                    "count": int(bucket["count"]),
                    "total_ms": round(bucket["total_ms"], 2),
                    "avg_ms": round(bucket["total_ms"] / bucket["count"], 2)
                    if bucket["count"]
                    else 0.0,
                    "max_ms": round(bucket["max_ms"], 2),
                }
                for (name, labels), bucket in self._timings.items()
            }

        task_success = self._total("task.success")
        task_failure = self._total("task.failure")
        completed = task_success + task_failure
        quality_decisions = {
            "pass": 0.0,
            "suspect": 0.0,
            "fail": 0.0,
        }
        for decision, value in self._group("quality.decision", "decision").items():
            quality_decisions[decision] = quality_decisions.get(decision, 0.0) + value
        by_stage: dict[str, dict[str, float]] = {}
        for labels, value in self._matching("quality.decision"):
            stage = labels.get("stage", "unknown")
            decision = labels.get("decision", "unknown")
            bucket = by_stage.setdefault(stage, {})
            bucket[decision] = round(bucket.get(decision, 0.0) + value, 4)
        dedup_groups = self._group("dedup.decision", "decision")
        dedup_total = sum(dedup_groups.values())
        dedup_duplicates = dedup_groups.get("duplicate", 0.0) + dedup_groups.get(
            "suspected_duplicate", 0.0
        )
        provider_calls = self._total("provider.calls")
        provider_failures = self._total("provider.failures")
        return {
            "uptime_seconds": round(time.time() - self.started_at, 2),
            "counters": dict(sorted(counters.items())),
            "timings": dict(sorted(timings.items())),
            "tasks": {
                "total": self._total("task.total"),
                "success": task_success,
                "failure": task_failure,
                "success_rate": round(task_success / completed, 4) if completed else 0.0,
                "failure_rate": round(task_failure / completed, 4) if completed else 0.0,
                "by_type": self._group("task.total", "task_type"),
                "duration_ms": self._timing_summary("task.duration_ms"),
            },
            "quality_gate": {
                "total": round(sum(quality_decisions.values()), 4),
                "pass": quality_decisions.get("pass", 0.0),
                "suspect": quality_decisions.get("suspect", 0.0),
                "fail": quality_decisions.get("fail", 0.0),
                "by_stage": by_stage,
            },
            "dedup": {
                "total": round(dedup_total, 4),
                "duplicate": dedup_groups.get("duplicate", 0.0),
                "suspected_duplicate": dedup_groups.get("suspected_duplicate", 0.0),
                "unique": dedup_groups.get("unique", 0.0),
                "dedup_rate": round(dedup_duplicates / dedup_total, 4)
                if dedup_total
                else 0.0,
            },
            "degradation": {
                "total": self._total("degradation.total"),
                "by_component": self._group("degradation.total", "component"),
            },
            "provider": {
                "calls": provider_calls,
                "failures": provider_failures,
                "success_rate": round(
                    (provider_calls - provider_failures) / provider_calls, 4
                )
                if provider_calls
                else 0.0,
                "latency_ms": self._timing_summary("provider.latency_ms"),
                "cost_placeholder": self._total("provider.cost_placeholder"),
            },
            "safety": {
                "blocks": self._total("safety.block"),
                "pii": self._total("safety.pii"),
                "by_category": self._group("safety.category", "category"),
            },
        }


__all__ = ["MetricsRegistry"]
