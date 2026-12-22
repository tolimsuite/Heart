"""V5-4 assembly of the /metrics JSON snapshot and alert evaluation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.ids import utc_now
from app.core.observability.alerting import evaluate_alerts


def _age_seconds(timestamp: Any) -> float:
    if not timestamp:
        return 0.0
    try:
        parsed = datetime.fromisoformat(str(timestamp))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        age = (utc_now() - parsed).total_seconds()
        return round(max(0.0, age), 2)
    except (TypeError, ValueError):
        return 0.0


def durable_queue_snapshot(db: Any) -> dict[str, Any]:
    """Read-only durable task queue counters for the diagnostics surface."""

    states = {"queued": 0, "leased": 0, "completed": 0, "failed": 0, "canceled": 0}
    oldest_age = 0.0
    available = True
    try:
        rows = db.fetchall(
            "SELECT state, COUNT(*) AS n FROM task_queue_job GROUP BY state"
        )
        for row in rows:
            states[str(row.get("state") or "unknown")] = int(row.get("n") or 0)
        oldest = db.fetchone(
            "SELECT MIN(created_at) AS oldest FROM task_queue_job "
            "WHERE state IN ('queued', 'leased')"
        ) or {}
        oldest_age = _age_seconds(oldest.get("oldest"))
    except Exception:
        available = False
    return {
        "available": available,
        "state_counts": dict(sorted(states.items())),
        "queued": int(states.get("queued", 0)),
        "leased": int(states.get("leased", 0)),
        "oldest_queued_age_seconds": oldest_age,
    }


def quota_snapshot(container: Any) -> dict[str, Any]:
    """Read-only quota usage summary in the configured quota window."""

    settings = container.settings
    try:
        limits = container.quota_service.limits()
    except Exception:
        limits = {
            "max_tokens": int(getattr(settings, "quota_max_tokens", 0) or 0),
            "max_duration_ms": int(getattr(settings, "quota_max_duration_ms", 0) or 0),
            "max_calls": int(getattr(settings, "quota_max_calls", 0) or 0),
            "max_cost_amount": float(getattr(settings, "quota_max_cost_amount", -1.0) or -1.0),
        }
    window_seconds = max(1, int(getattr(settings, "quota_window_seconds", 86400) or 86400))
    cutoff = (utc_now() - timedelta(seconds=window_seconds)).isoformat(
        timespec="milliseconds"
    )
    usage = {"calls": 0, "tokens": 0, "duration_ms": 0, "cost_placeholder": 0.0, "cost_amount": 0.0}
    available = True
    try:
        row = container.db.fetchone(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(token_count), 0) AS tokens, "
            "COALESCE(SUM(duration_ms), 0) AS duration_ms, "
            "COALESCE(SUM(cost_placeholder), 0) AS cost_placeholder, "
            "COALESCE(SUM(cost_amount), 0) AS cost_amount "
            "FROM model_usage WHERE created_at >= ?",
            (cutoff,),
        ) or {}
        usage = {
            "calls": int(row.get("calls") or 0),
            "tokens": int(row.get("tokens") or 0),
            "duration_ms": int(row.get("duration_ms") or 0),
            "cost_placeholder": round(float(row.get("cost_placeholder") or 0.0), 6),
            "cost_amount": round(float(row.get("cost_amount") or 0.0), 6),
        }
    except Exception:
        available = False
    ratios: dict[str, float] = {}
    for key, limit_key in (
        ("tokens", "max_tokens"),
        ("duration_ms", "max_duration_ms"),
        ("calls", "max_calls"),
        ("cost_amount", "max_cost_amount"),
    ):
        limit = float(limits.get(limit_key, 0) or 0)
        if limit < 0:
            continue
        if limit == 0:
            ratios[key] = 0.0
        else:
            ratios[key] = round(float(usage.get(key, 0) or 0.0) / limit, 4)
    return {
        "available": available,
        "enabled": bool(getattr(settings, "quota_enforcement_enabled", False)),
        "window_seconds": window_seconds,
        "limits": limits,
        "usage": usage,
        "ratios": ratios,
        "max_usage_ratio": max(ratios.values(), default=0.0),
    }


def build_metrics_payload(container: Any) -> dict[str, Any]:
    """Build the JSON-compatible /metrics snapshot (existing keys preserved)."""

    snapshot = container.metrics.snapshot()
    backends = {
        name: status.as_dict()
        for name, status in container.backend_status.all().items()
    }
    try:
        offline_eval_metrics = container.offline_eval_service.metrics_summary()
        calibration_metrics = container.calibration_service.metrics_summary()
        review_metrics = container.review_decision_service.metrics_summary()
        shadow_metrics = container.shadow_eval_service.metrics_summary()
    except Exception:
        offline_eval_metrics = {}
        calibration_metrics = {}
        review_metrics = {}
        shadow_metrics = {}
    payload = {
        "service": "heart",
        **snapshot,
        "degraded": any(item["degraded"] for item in backends.values()),
        "backends": backends,
        "circuit_breaker": container.circuit_breaker.snapshot(),
        "offline_eval": offline_eval_metrics,
        "calibration": calibration_metrics,
        "review_feedback": review_metrics,
        "reviews": review_metrics,
        "shadow_eval": shadow_metrics,
        "events": (
            container.event_bus.metrics_summary()
            if hasattr(container, "event_bus")
            else {}
        ),
        "webhooks": (
            container.webhook_service.metrics_summary()
            if hasattr(container, "webhook_service")
            else {}
        ),
        "policies": (
            container.policy_engine.metrics_summary()
            if hasattr(container, "policy_engine")
            else {}
        ),
        "storage_tiering": (
            container.storage_tiering_service.metrics_summary()
            if hasattr(container, "storage_tiering_service")
            else {}
        ),
        "knowledge_graph": (
            container.knowledge_graph_service.metrics_summary()
            if hasattr(container, "knowledge_graph_service")
            else {}
        ),
        "scheduler": (
            container.scheduler_service.metrics_summary()
            if hasattr(container, "scheduler_service")
            else {}
        ),
    }
    payload["durable_queue"] = durable_queue_snapshot(container.db)
    payload["quota"] = quota_snapshot(container)
    payload["alerts"] = evaluate_alerts(payload, settings=container.settings)
    return payload


__all__ = [
    "build_metrics_payload",
    "durable_queue_snapshot",
    "quota_snapshot",
]
