"""V5-4 stateless threshold-based alert evaluation for gateway metrics."""

from __future__ import annotations

from typing import Any, Mapping

from app.domain.ids import iso_now


def _number(value: Any, default: float = 0.0) -> float:
    try:
        if isinstance(value, bool):
            return float(value)
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return numerator / denominator


def _thresholds(settings: Any) -> dict[str, Any]:
    return {
        "min_samples": max(1, _int(getattr(settings, "alert_min_samples", 5), 5)),
        "task_failure_rate": _number(getattr(settings, "alert_task_failure_rate_threshold", 0.2), 0.2),
        "quality_fail_rate": _number(getattr(settings, "alert_quality_fail_rate_threshold", 0.2), 0.2),
        "provider_failure_rate": _number(getattr(settings, "alert_provider_failure_rate_threshold", 0.2), 0.2),
        "task_latency_ms": max(1, _int(getattr(settings, "alert_task_latency_ms", 60_000), 60_000)),
        "queue_backlog": max(1, _int(getattr(settings, "alert_queue_backlog_threshold", 20), 20)),
        "queue_age_seconds": max(1, _int(getattr(settings, "alert_queue_age_seconds", 300), 300)),
        "dlq_open": max(1, _int(getattr(settings, "alert_dlq_open_threshold", 1), 1)),
        "quota_usage_ratio": _number(getattr(settings, "alert_quota_usage_ratio_threshold", 0.9), 0.9),
        "cost_placeholder": max(0.0, _number(getattr(settings, "alert_cost_placeholder_threshold", 0.0), 0.0)),
    }


def evaluate_alerts(
    metrics_payload: Mapping[str, Any],
    *,
    settings: Any,
) -> dict[str, Any]:
    """Evaluate active alerts from one /metrics-shaped payload snapshot.

    Evaluation is intentionally stateless: an alert disappears as soon as its
    underlying condition is no longer true on the next call. Only codes, fixed
    thresholds and aggregate values are returned; no prompts or secrets are
    included.
    """

    generated_at = iso_now()
    thresholds = _thresholds(settings)
    enabled = bool(getattr(settings, "alerting_enabled", True))
    base = {
        "enabled": enabled,
        "status": "disabled" if not enabled else "ok",
        "active_count": 0,
        "critical_count": 0,
        "warning_count": 0,
        "alerts": [],
        "thresholds": thresholds,
        "generated_at": generated_at,
    }
    if not enabled:
        return base

    active: list[dict[str, Any]] = []

    def add(
        code: str,
        severity: str,
        summary: str,
        value: float | int,
        threshold: float | int,
        details: dict[str, Any] | None = None,
    ) -> None:
        active.append(
            {
                "code": code,
                "severity": severity,
                "summary": summary,
                "value": value,
                "threshold": threshold,
                "details": details or {},
            }
        )

    backends = metrics_payload.get("backends") or {}
    degraded = sorted(
        name
        for name, state in backends.items()
        if isinstance(state, Mapping) and bool(state.get("degraded"))
    )
    if degraded:
        add(
            "degraded_backend",
            "critical",
            f"{len(degraded)} degraded backend(s): {', '.join(degraded)}",
            len(degraded),
            1,
            {"components": degraded},
        )

    min_samples = thresholds["min_samples"]
    tasks = metrics_payload.get("tasks") or {}
    task_total = _number(tasks.get("total"))
    task_failures = _number(tasks.get("failure"))
    if task_total >= min_samples:
        rate = _ratio(task_failures, task_total)
        if rate >= thresholds["task_failure_rate"]:
            add(
                "task_failure_rate_high",
                "warning",
                f"task failure rate {rate:.2%} over {int(task_total)} completed task(s)",
                round(rate, 4),
                thresholds["task_failure_rate"],
                {"total": int(task_total), "failures": int(task_failures)},
            )

    quality = metrics_payload.get("quality_gate") or {}
    quality_total = _number(quality.get("total"))
    quality_fail = _number(quality.get("fail"))
    if quality_total >= min_samples:
        rate = _ratio(quality_fail, quality_total)
        if rate >= thresholds["quality_fail_rate"]:
            add(
                "quality_fail_rate_high",
                "warning",
                f"quality fail rate {rate:.2%} over {int(quality_total)} decision(s)",
                round(rate, 4),
                thresholds["quality_fail_rate"],
                {"total": int(quality_total), "fail": int(quality_fail)},
            )

    provider = metrics_payload.get("provider") or {}
    provider_calls = _number(provider.get("calls"))
    provider_failures = _number(provider.get("failures"))
    if provider_calls >= min_samples:
        rate = _ratio(provider_failures, provider_calls)
        if rate >= thresholds["provider_failure_rate"]:
            add(
                "provider_failure_rate_high",
                "warning",
                f"provider failure rate {rate:.2%} over {int(provider_calls)} call(s)",
                round(rate, 4),
                thresholds["provider_failure_rate"],
                {"calls": int(provider_calls), "failures": int(provider_failures)},
            )

    duration = tasks.get("duration_ms") or {}
    max_ms = _number(duration.get("max_ms"))
    if max_ms >= thresholds["task_latency_ms"]:
        add(
            "task_latency_high",
            "warning",
            f"task max duration {max_ms:.1f} ms exceeds threshold",
            round(max_ms, 2),
            thresholds["task_latency_ms"],
            {"count": int(_number(duration.get("count")))},
        )

    queue = metrics_payload.get("durable_queue") or {}
    queued = _int(queue.get("queued"))
    if queued >= thresholds["queue_backlog"]:
        add(
            "durable_queue_backlog_high",
            "warning",
            f"{queued} durable task(s) waiting in queue",
            queued,
            thresholds["queue_backlog"],
            {"leased": _int(queue.get("leased"))},
        )
    oldest_age = _number(queue.get("oldest_queued_age_seconds"))
    if oldest_age >= thresholds["queue_age_seconds"]:
        add(
            "durable_queue_oldest_age_high",
            "warning",
            f"oldest queued durable task has waited {oldest_age:.1f}s",
            round(oldest_age, 2),
            thresholds["queue_age_seconds"],
            {"queued": queued},
        )

    events = metrics_payload.get("events") or {}
    dlq_open = _int(events.get("dlq_open"))
    if dlq_open >= thresholds["dlq_open"]:
        add(
            "event_dlq_open",
            "warning",
            f"{dlq_open} open DLQ event(s)",
            dlq_open,
            thresholds["dlq_open"],
            {},
        )

    quota = metrics_payload.get("quota") or {}
    max_ratio_raw = quota.get("max_usage_ratio")
    if max_ratio_raw is not None:
        max_ratio = _number(max_ratio_raw)
        if max_ratio >= thresholds["quota_usage_ratio"]:
            add(
                "quota_usage_high",
                "warning",
                f"quota usage ratio {max_ratio:.2%} reached configured threshold",
                round(max_ratio, 4),
                thresholds["quota_usage_ratio"],
                {"window_seconds": _int(quota.get("window_seconds"))},
            )

    cost_threshold = thresholds["cost_placeholder"]
    billing = metrics_payload.get("billing_usage") or {}
    cost = _number(billing.get("cost_placeholder"))
    if cost_threshold > 0 and cost >= cost_threshold:
        add(
            "model_cost_high",
            "warning",
            f"model cost placeholder {cost:.4f} reached configured threshold",
            round(cost, 6),
            cost_threshold,
            {"tokens": _int(billing.get("tokens")), "calls": _int(billing.get("calls"))},
        )

    active.sort(key=lambda item: (0 if item["severity"] == "critical" else 1, item["code"]))
    critical_count = sum(1 for item in active if item["severity"] == "critical")
    warning_count = sum(1 for item in active if item["severity"] == "warning")
    return {
        **base,
        "status": "alerting" if active else "ok",
        "active_count": len(active),
        "critical_count": critical_count,
        "warning_count": warning_count,
        "alerts": active,
    }


__all__ = ["evaluate_alerts"]
