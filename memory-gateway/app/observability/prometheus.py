"""V5-4 dependency-free Prometheus text rendering for /metrics snapshots."""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Mapping


_METRIC_PREFIX = "memory_gateway_"


def _escape_label_value(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels_text(labels: Mapping[str, Any] | None) -> str:
    if not labels:
        return ""
    parts = [
        f'{key}="{_escape_label_value(value)}"'
        for key, value in sorted(labels.items())
        if value is not None
    ]
    return "{" + ",".join(parts) + "}" if parts else ""


def _number(value: Any) -> str | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return str(int(number))
    return format(number, ".12g")


def _metric_name(raw: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_:]", "_", str(raw))
    if not name:
        name = "metric"
    if not name.startswith(_METRIC_PREFIX):
        name = _METRIC_PREFIX + name
    if not (name[0].isalpha() or name[0] == "_"):
        name = "_" + name
    return name


def _split_key(key: str) -> tuple[str, dict[str, str]]:
    """Split MetricsRegistry snapshot keys such as name|k=v,k2=v2."""

    name, sep, label_blob = str(key).partition("|")
    labels: dict[str, str] = {}
    if sep and label_blob:
        for chunk in label_blob.split(","):
            label, eq, value = chunk.partition("=")
            if eq and label:
                labels[label] = value
    return name, labels


class _PrometheusWriter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.families: set[str] = set()

    def add(
        self,
        name: str,
        help_text: str,
        metric_type: str,
        samples: Iterable[tuple[Mapping[str, Any] | None, Any]],
    ) -> None:
        rows = [(labels or {}, value) for labels, value in samples if _number(value) is not None]
        if not rows:
            return
        name = _metric_name(name)
        if name not in self.families:
            self.families.add(name)
            clean_help = str(help_text).replace("\n", " ")
            self.lines.append(f"# HELP {name} {clean_help}")
            self.lines.append(f"# TYPE {name} {metric_type}")
        for labels, value in rows:
            self.lines.append(f"{name}{_labels_text(labels)} {_number(value)}")


def _ratio(numerator: Any, denominator: Any) -> float:
    try:
        top = float(numerator)
        bottom = float(denominator)
    except (TypeError, ValueError):
        return 0.0
    return top / bottom if bottom > 0 else 0.0


def render_prometheus(payload: Mapping[str, Any]) -> str:
    """Render the JSON /metrics shape as Prometheus text exposition format."""

    writer = _PrometheusWriter()
    writer.add(
        "memory_gateway_info",
        "memory-gateway diagnostics information",
        "gauge",
        [
            (
                {"service": payload.get("service", "memory-gateway")},
                1,
            )
        ],
    )
    writer.add(
        "memory_gateway_uptime_seconds",
        "Seconds since the metrics registry started",
        "gauge",
        [({}, payload.get("uptime_seconds", 0))],
    )
    writer.add(
        "memory_gateway_degraded",
        "1 when any backend is degraded, else 0",
        "gauge",
        [({}, 1 if payload.get("degraded") else 0)],
    )

    backends = payload.get("backends") or {}
    writer.add(
        "memory_gateway_backend_degraded",
        "Degraded flag for each configured backend",
        "gauge",
        [
            ({"component": name}, 1 if state.get("degraded") else 0)
            for name, state in backends.items()
            if isinstance(state, Mapping)
        ],
    )

    alerts = payload.get("alerts") or {}
    writer.add(
        "memory_gateway_alerting_enabled",
        "1 when alert evaluation is enabled, else 0",
        "gauge",
        [({}, 1 if alerts.get("enabled") else 0)],
    )
    writer.add(
        "memory_gateway_alerts_active",
        "Number of active alert findings",
        "gauge",
        [({}, alerts.get("active_count", 0))],
    )
    writer.add(
        "memory_gateway_alerts_critical",
        "Number of active critical alert findings",
        "gauge",
        [({}, alerts.get("critical_count", 0))],
    )
    writer.add(
        "memory_gateway_alerts_warning",
        "Number of active warning alert findings",
        "gauge",
        [({}, alerts.get("warning_count", 0))],
    )
    active_alerts = alerts.get("alerts") or []
    writer.add(
        "memory_gateway_alert_active",
        "1 for each currently active alert code",
        "gauge",
        [
            (
                {"code": alert.get("code"), "severity": alert.get("severity")},
                1,
            )
            for alert in active_alerts
            if isinstance(alert, Mapping)
        ],
    )
    writer.add(
        "memory_gateway_alert_value",
        "Observed value for each currently active alert code",
        "gauge",
        [
            (
                {"code": alert.get("code"), "severity": alert.get("severity")},
                alert.get("value", 0),
            )
            for alert in active_alerts
            if isinstance(alert, Mapping)
        ],
    )

    tasks = payload.get("tasks") or {}
    writer.add(
        "memory_gateway_tasks_success_rate",
        "Completed task success rate for the process",
        "gauge",
        [({}, tasks.get("success_rate", 0))],
    )
    writer.add(
        "memory_gateway_tasks_failure_rate",
        "Completed task failure rate for the process",
        "gauge",
        [({}, tasks.get("failure_rate", 0))],
    )
    duration = tasks.get("duration_ms") or {}
    writer.add(
        "memory_gateway_task_duration_ms_max",
        "Maximum observed task duration in milliseconds",
        "gauge",
        [({}, duration.get("max_ms", 0))],
    )

    quality = payload.get("quality_gate") or {}
    writer.add(
        "memory_gateway_quality_gate_fail_rate",
        "Quality gate fail rate over all recorded decisions",
        "gauge",
        [({}, round(_ratio(quality.get("fail", 0), quality.get("total", 0)), 4))],
    )
    provider = payload.get("provider") or {}
    writer.add(
        "memory_gateway_provider_success_rate",
        "Provider call success rate for the process",
        "gauge",
        [({}, provider.get("success_rate", 0))],
    )
    writer.add(
        "memory_gateway_provider_cost_placeholder_total",
        "Placeholder provider cost recorded by in-process metrics",
        "gauge",
        [({}, provider.get("cost_placeholder", 0))],
    )

    events = payload.get("events") or {}
    writer.add(
        "memory_gateway_dlq_open",
        "Number of open event DLQ entries",
        "gauge",
        [({}, events.get("dlq_open", 0))],
    )
    billing = payload.get("billing_usage") or {}
    writer.add(
        "memory_gateway_model_usage_calls_total",
        "Total model_usage records in the database",
        "gauge",
        [({}, billing.get("calls", 0))],
    )
    writer.add(
        "memory_gateway_model_usage_tokens_total",
        "Total tokens recorded in model_usage",
        "gauge",
        [({}, billing.get("tokens", 0))],
    )
    writer.add(
        "memory_gateway_model_usage_cost_placeholder_total",
        "Total cost placeholder recorded in model_usage",
        "gauge",
        [({}, billing.get("cost_placeholder", 0))],
    )
    quota = payload.get("quota") or {}
    writer.add(
        "memory_gateway_quota_usage_ratio_max",
        "Highest quota window usage ratio across token/duration/call limits",
        "gauge",
        [({}, quota.get("max_usage_ratio", 0))],
    )
    writer.add(
        "memory_gateway_quota_enabled",
        "1 when quota enforcement is enabled",
        "gauge",
        [({}, 1 if quota.get("enabled") else 0)],
    )

    queue = payload.get("durable_queue") or {}
    state_counts = queue.get("state_counts") or {}
    writer.add(
        "memory_gateway_durable_queue_jobs",
        "Durable task queue jobs by state",
        "gauge",
        [({"state": state}, count) for state, count in state_counts.items()],
    )
    writer.add(
        "memory_gateway_durable_queue_oldest_queued_age_seconds",
        "Age in seconds of the oldest queued or leased durable task",
        "gauge",
        [({}, queue.get("oldest_queued_age_seconds", 0))],
    )
    writer.add(
        "memory_gateway_durable_queue_queued",
        "Number of durable tasks waiting to be claimed",
        "gauge",
        [({}, queue.get("queued", 0))],
    )
    writer.add(
        "memory_gateway_durable_queue_leased",
        "Number of durable tasks currently leased by workers",
        "gauge",
        [({}, queue.get("leased", 0))],
    )

    # Export every existing snapshot counter and timing family without losing
    # arbitrary application counters added by other modules.
    counters = payload.get("counters") or {}
    for key, value in counters.items():
        raw_name, labels = _split_key(key)
        writer.add(
            _metric_name(raw_name),
            "Snapshot counter from memory-gateway MetricsRegistry",
            "counter",
            [(labels, value)],
        )
    timings = payload.get("timings") or {}
    timing_keys: dict[str, list[tuple[dict[str, str], Mapping[str, Any]]]] = {}
    for key, bucket in timings.items():
        if not isinstance(bucket, Mapping):
            continue
        raw_name, labels = _split_key(key)
        timing_keys.setdefault(raw_name, []).append((labels, bucket))
    for raw_name, rows in timing_keys.items():
        base = _metric_name(raw_name)
        writer.add(
            base + "_count",
            "Count for timing snapshot metric " + raw_name,
            "gauge",
            [(labels, bucket.get("count", 0)) for labels, bucket in rows],
        )
        writer.add(
            base + "_avg_ms",
            "Average milliseconds for timing snapshot metric " + raw_name,
            "gauge",
            [(labels, bucket.get("avg_ms", 0)) for labels, bucket in rows],
        )
        writer.add(
            base + "_max_ms",
            "Maximum milliseconds for timing snapshot metric " + raw_name,
            "gauge",
            [(labels, bucket.get("max_ms", 0)) for labels, bucket in rows],
        )
        writer.add(
            base + "_sum_ms",
            "Total milliseconds for timing snapshot metric " + raw_name,
            "gauge",
            [(labels, bucket.get("total_ms", 0)) for labels, bucket in rows],
        )
    return "\n".join(writer.lines) + "\n"


__all__ = ["render_prometheus"]
