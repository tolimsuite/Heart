from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.domain.ids import iso_now
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "obs.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_metrics_json_compat_and_prometheus_alerts_endpoints(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path))) as client:
        metrics_response = client.get("/metrics")
        assert metrics_response.status_code == 200
        metrics = metrics_response.json()
        assert {
            "counters", "timings", "tasks", "quality_gate", "dedup",
            "degradation", "provider", "safety", "backends", "degraded",
        } <= set(metrics)
        assert {"durable_queue", "quota", "alerts"} <= set(metrics)
        assert metrics["alerts"]["status"] == "ok"
        assert metrics["alerts"]["enabled"] is True
        assert metrics["durable_queue"]["queued"] == 0
        assert metrics["durable_queue"]["state_counts"]["completed"] == 0
        assert metrics["quota"]["limits"]["max_tokens"] == 1_000_000
        assert metrics["quota"]["max_usage_ratio"] == 0.0

        plain = client.get("/metrics", params={"format": "prometheus"})
        assert plain.status_code == 200
        assert plain.headers["content-type"].startswith("text/plain")
        text = plain.text
        assert "# HELP memory_gateway_info" in text
        assert "memory_gateway_degraded 0" in text
        assert 'memory_gateway_backend_degraded{component="database"} 0' in text
        assert "memory_gateway_durable_queue_queued 0" in text
        assert "memory_gateway_quota_usage_ratio_max 0" in text
        assert "memory_gateway_alerts_active 0" in text
        assert 'memory_gateway_alert_active{' not in text
        assert "memory_gateway_model_usage_calls_total" in text

        assert client.get("/metrics", params={"format": "json"}).json()["alerts"]["status"] == "ok"
        assert client.get("/metrics", params={"format": "something-else"}).headers["content-type"].startswith("application/json")
        alerts = client.get("/alerts")
        assert alerts.status_code == 200
        assert alerts.json()["status"] == "ok"
        assert alerts.json()["alerts"] == []


def test_alerts_endpoint_reports_degraded_backend_and_prometheus_exports_it(tmp_path: Path) -> None:
    settings = _settings(tmp_path, event_bus_backend="redis", redis_url=None)
    with TestClient(create_app(settings)) as client:
        alerts = client.get("/alerts").json()
        assert alerts["status"] == "alerting"
        codes = {item["code"] for item in alerts["alerts"]}
        assert "degraded_backend" in codes
        degraded = next(item for item in alerts["alerts"] if item["code"] == "degraded_backend")
        assert degraded["severity"] == "critical"
        assert "event_bus" in degraded["details"]["components"]
        assert alerts["critical_count"] >= 1

        metrics = client.get("/metrics").json()
        assert metrics["alerts"]["status"] == "alerting"
        assert metrics["degraded"] is True
        text = client.get("/metrics?format=prometheus").text
        assert 'memory_gateway_backend_degraded{component="event_bus"} 1' in text
        assert 'memory_gateway_alert_active{code="degraded_backend",severity="critical"} 1' in text


def test_quality_gate_failure_drives_quality_alert(tmp_path: Path) -> None:
    settings = _settings(tmp_path, alert_min_samples=1, alert_quality_fail_rate_threshold=0.2)
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/v1/generation/tasks",
            json={
                "raw_prompt": "生成雨夜街头追逐视频，5秒，16:9，有环境声和字幕",
                "options": {"simulation_mode": "quality_fail"},
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "failed_quality_gate"
        alerts = client.get("/alerts").json()
        assert alerts["status"] == "alerting"
        assert "quality_fail_rate_high" in {item["code"] for item in alerts["alerts"]}
        assert "memory_gateway_quality_gate_fail_rate " in client.get("/metrics?format=prometheus").text


def test_durable_queue_metrics_and_threshold_alerts(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        alert_queue_backlog_threshold=1,
        alert_queue_age_seconds=1,
    )
    with TestClient(create_app(settings)) as client:
        db = client.app.state.container.db
        now = iso_now()
        db.execute(
            "INSERT INTO task_queue_job (task_id, job_type, payload_json, state, "
            "attempts, max_attempts, available_at, lease_owner, lease_expires_at, "
            "last_error, created_at, updated_at) VALUES (?, 'video_decompose', '{}', "
            "'queued', 0, 2, NULL, NULL, NULL, NULL, ?, ?)",
            ("task_alert_queue", "2000-01-01T00:00:00.000+00:00", now),
        )
        metrics = client.get("/metrics").json()
        assert metrics["durable_queue"]["queued"] == 1
        assert metrics["durable_queue"]["state_counts"]["queued"] == 1
        assert metrics["durable_queue"]["oldest_queued_age_seconds"] > 1
        alerts = client.get("/alerts").json()
        codes = {item["code"] for item in alerts["alerts"]}
        assert {"durable_queue_backlog_high", "durable_queue_oldest_age_high"} <= codes
        text = client.get("/metrics?format=prometheus").text
        assert 'memory_gateway_durable_queue_jobs{state="queued"} 1' in text
        assert 'memory_gateway_alert_active{code="durable_queue_backlog_high",severity="warning"} 1' in text


def test_alerting_can_be_disabled_without_hiding_metrics(tmp_path: Path) -> None:
    with TestClient(create_app(_settings(tmp_path, alerting_enabled=False))) as client:
        alerts = client.get("/alerts").json()
        assert alerts["enabled"] is False
        assert alerts["status"] == "disabled"
        assert alerts["alerts"] == []
        metrics = client.get("/metrics").json()
        assert metrics["alerts"]["status"] == "disabled"
        assert "counters" in metrics
        assert "memory_gateway_alerts_active 0" in client.get("/metrics?format=prometheus").text
