from __future__ import annotations

import logging

from app.core.observability.logging import AccessLogRedactionFilter

import json
from types import SimpleNamespace
from typing import Any

from app.core.observability.alerting import evaluate_alerts
from app.core.observability.prometheus import render_prometheus
from app.core.observability.snapshot import durable_queue_snapshot, quota_snapshot


def _settings(**overrides: Any) -> SimpleNamespace:
    values = dict(
        alerting_enabled=True,
        alert_min_samples=5,
        alert_task_failure_rate_threshold=0.20,
        alert_quality_fail_rate_threshold=0.20,
        alert_provider_failure_rate_threshold=0.20,
        alert_task_latency_ms=60_000,
        alert_queue_backlog_threshold=20,
        alert_queue_age_seconds=300,
        alert_dlq_open_threshold=1,
        alert_quota_usage_ratio_threshold=0.90,
        alert_cost_placeholder_threshold=0.0,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _healthy_payload() -> dict[str, Any]:
    return {
        "degraded": False,
        "backends": {"database": {"degraded": False}, "event_bus": {"degraded": False}},
        "tasks": {"total": 10, "failure": 0, "failure_rate": 0.0, "duration_ms": {"max_ms": 10}},
        "quality_gate": {"total": 10, "pass": 10, "suspect": 0, "fail": 0},
        "provider": {"calls": 10, "failures": 0, "success_rate": 1.0, "cost_placeholder": 0.0},
        "events": {"dlq_open": 0},
        "durable_queue": {
            "queued": 0,
            "leased": 0,
            "state_counts": {"queued": 0, "leased": 0, "completed": 0},
            "oldest_queued_age_seconds": 0.0,
        },
        "quota": {"max_usage_ratio": 0.0, "window_seconds": 86400},
    }


def _codes(result: dict[str, Any]) -> set[str]:
    return {item["code"] for item in result["alerts"]}


def test_healthy_payload_and_alerting_disabled() -> None:
    healthy = evaluate_alerts(_healthy_payload(), settings=_settings())
    assert healthy["enabled"] is True
    assert healthy["status"] == "ok"
    assert healthy["active_count"] == 0
    assert healthy["alerts"] == []
    assert healthy["thresholds"]["min_samples"] == 5

    disabled = evaluate_alerts(
        {**_healthy_payload(), "degraded": True, "backends": {"db": {"degraded": True}}},
        settings=_settings(alerting_enabled=False),
    )
    assert disabled["enabled"] is False
    assert disabled["status"] == "disabled"
    assert disabled["alerts"] == []


def test_degraded_backend_is_critical_and_recovers_after_state_change() -> None:
    payload = _healthy_payload()
    payload["degraded"] = True
    payload["backends"]["event_bus"] = {"degraded": True, "reason": "secret-free-reason"}
    result = evaluate_alerts(payload, settings=_settings())
    assert result["status"] == "alerting"
    assert result["critical_count"] == 1
    alert = result["alerts"][0]
    assert alert["code"] == "degraded_backend"
    assert alert["severity"] == "critical"
    assert alert["value"] == 1
    assert alert["details"]["components"] == ["event_bus"]
    assert "secret-free-reason" not in json.dumps(result)

    payload["degraded"] = False
    payload["backends"]["event_bus"] = {"degraded": False}
    assert "degraded_backend" not in _codes(evaluate_alerts(payload, settings=_settings()))


def test_failure_rate_alerts_need_min_samples_and_sort_critical_first() -> None:
    payload = _healthy_payload()
    payload["tasks"].update({"total": 10, "failure": 3})
    payload["quality_gate"].update({"total": 10, "fail": 4})
    payload["provider"].update({"calls": 10, "failures": 5})
    result = evaluate_alerts(payload, settings=_settings())
    assert {"task_failure_rate_high", "quality_fail_rate_high", "provider_failure_rate_high"} <= _codes(result)
    assert result["warning_count"] == 3

    # Add a critical degraded backend; critical alerts must sort before warnings.
    payload["degraded"] = True
    payload["backends"]["event_bus"]["degraded"] = True
    sorted_result = evaluate_alerts(payload, settings=_settings())
    assert sorted_result["alerts"][0]["severity"] == "critical"
    assert sorted_result["critical_count"] == 1

    suppressed = evaluate_alerts(payload, settings=_settings(alert_min_samples=11))
    assert {"task_failure_rate_high", "quality_fail_rate_high", "provider_failure_rate_high"}.isdisjoint(_codes(suppressed))


def test_latency_dlq_queue_and_quota_thresholds_are_inclusive() -> None:
    payload = _healthy_payload()
    payload["tasks"]["duration_ms"]["max_ms"] = 60_000
    payload["events"]["dlq_open"] = 1
    payload["durable_queue"].update({"queued": 20, "oldest_queued_age_seconds": 300})
    payload["quota"]["max_usage_ratio"] = 0.90
    result = evaluate_alerts(payload, settings=_settings())
    assert {
        "task_latency_high",
        "event_dlq_open",
        "durable_queue_backlog_high",
        "durable_queue_oldest_age_high",
        "quota_usage_high",
    } <= _codes(result)
    values = {item["code"]: item for item in result["alerts"]}
    assert values["durable_queue_backlog_high"]["value"] == 20
    assert values["event_dlq_open"]["threshold"] == 1

    below = _healthy_payload()
    below["tasks"]["duration_ms"]["max_ms"] = 59_999
    below["events"]["dlq_open"] = 0
    below["durable_queue"].update({"queued": 19, "oldest_queued_age_seconds": 299.9})
    below["quota"]["max_usage_ratio"] = 0.8999
    assert evaluate_alerts(below, settings=_settings())["alerts"] == []


def test_prometheus_text_contains_core_metrics_alerts_and_safe_escaping() -> None:
    payload = _healthy_payload()
    payload.update({
        "service": "heart",
        "uptime_seconds": 12.5,
        "counters": {"task.total|task_type=video_decompose": 2, "custom.metric|label=va\"lue\nnext": 3},
        "timings": {
            "task.duration_ms|task_type=video_decompose": {
                "count": 2, "total_ms": 25.5, "avg_ms": 12.75, "max_ms": 20.0
            }
        },
        "alerts": evaluate_alerts(
            {**_healthy_payload(), "degraded": True, "backends": {"database": {"degraded": False}, "event_bus": {"degraded": True}}},
            settings=_settings(),
        ),
    })
    payload["backends"]["event_bus"] = {"degraded": True}
    text = render_prometheus(payload)
    assert "# HELP memory_gateway_info" in text
    assert "# TYPE memory_gateway_backend_degraded gauge" in text
    assert 'memory_gateway_backend_degraded{component="event_bus"} 1' in text
    assert 'memory_gateway_alert_active{code="degraded_backend",severity="critical"} 1' in text
    assert "memory_gateway_durable_queue_jobs{state=\"queued\"} 0" in text
    assert "memory_gateway_quality_gate_fail_rate 0" in text
    assert "memory_gateway_task_total{task_type=\"video_decompose\"} 2" in text
    assert 'label="va\\"lue\\nnext"' in text
    assert "memory_gateway_task_duration_ms_count{task_type=\"video_decompose\"} 2" in text
    assert "memory_gateway_task_duration_ms_avg_ms{task_type=\"video_decompose\"} 12.75" in text
    assert text.endswith("\n")


def test_snapshot_helpers_degrade_safely_when_queries_fail() -> None:
    class BadDb:
        def fetchall(self, *args, **kwargs):
            raise RuntimeError("db down")

        def fetchone(self, *args, **kwargs):
            raise RuntimeError("db down")

    queue = durable_queue_snapshot(BadDb())
    assert queue["available"] is False
    assert queue["queued"] == 0 and queue["leased"] == 0
    assert queue["oldest_queued_age_seconds"] == 0.0

    class QuotaService:
        def limits(self):
            return {"max_tokens": 100, "max_duration_ms": 1000, "max_calls": 10}

    container = SimpleNamespace(
        settings=SimpleNamespace(
            quota_window_seconds=60,
            quota_max_tokens=100,
            quota_max_duration_ms=1000,
            quota_max_calls=10,
            quota_enforcement_enabled=True,
        ),
        quota_service=QuotaService(),
        db=BadDb(),
    )
    quota = quota_snapshot(container)
    assert quota["available"] is False
    assert quota["usage"]["calls"] == 0
    assert quota["max_usage_ratio"] == 0.0


def test_access_log_redaction_filter_masks_oidc_query_values() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "127.0.0.1:1234",
            "GET",
            "/auth/brainid/callback?code=unit-code&state=unit-state&page=2",
            "1.1",
            302,
        ),
        None,
    )
    assert AccessLogRedactionFilter().filter(record) is True
    rendered = record.getMessage()
    assert "unit-code" not in rendered
    assert "unit-state" not in rendered
    assert "code=<redacted>" in rendered
    assert "state=<redacted>" in rendered
    assert "page=2" in rendered
