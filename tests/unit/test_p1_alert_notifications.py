from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.core.observability.alert_notification import AlertNotificationService
from app.core.observability.audit import AuditService
from app.core.observability.metrics import MetricsRegistry
from app.domain.ids import iso_now
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]
SECRET = "unit-alert-signing-secret"
URL = "https://alerts.example.test/heart-hook"


def _settings(tmp_path: Path, **overrides) -> Settings:
    data = tmp_path / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "alerts.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        alert_notifications_enabled=True,
        alert_webhook_url=URL,
        alert_webhook_secret=SECRET,
        url_fetch_allowed_hosts="alerts.example.test",
        alert_notification_cooldown_seconds=300,
        alert_notification_retry_backoff_ms=1000,
    )
    values.update(overrides)
    return Settings(**values)


class FakeClient:
    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code
        self.calls: list[dict] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return SimpleNamespace(status_code=self.status_code)


def _snapshot(*alerts) -> dict:
    return {
        "alerts": {
            "generated_at": iso_now(),
            "alerts": list(alerts),
        }
    }


def _alert(code: str = "task_failure_rate_high", severity: str = "warning") -> dict:
    return {
        "code": code,
        "severity": severity,
        "summary": "aggregate threshold crossed",
        "value": 0.5,
        "threshold": 0.2,
        "details": {"total": 10, "failures": 5},
    }


def test_alert_notification_signs_cools_down_persists_and_resolves(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    client = FakeClient()
    service = AlertNotificationService(
        db,
        settings,
        audit=AuditService(db),
        metrics=MetricsRegistry(),
        http_client=client,
    )
    summary = service.dispatch(_snapshot(_alert()))
    assert summary == {
        "enabled": True, "sent": 1, "failed": 0, "skipped": 0, "resolved": 0, "active": 1
    }
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == URL
    body = call["content"]
    payload = json.loads(body)
    assert payload["schema"] == "heart.alert.v1"
    assert payload["event"] == "triggered"
    assert payload["code"] == "task_failure_rate_high"
    assert payload["severity"] == "warning"
    assert SECRET not in body.decode()
    expected = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert call["headers"]["X-Heart-Alert-Signature"] == expected
    row = db.fetchone("SELECT * FROM alert_notification WHERE alert_code = ?", ("task_failure_rate_high",))
    assert row["status"] == "notified" and row["attempts"] == 1
    assert row["next_attempt_at"] > iso_now()

    # Cooldown is durable, so another instance sharing the DB also skips.
    second_instance = AlertNotificationService(db, settings, audit=AuditService(db), http_client=client)
    again = second_instance.dispatch(_snapshot(_alert()))
    assert again["skipped"] == 1 and again["sent"] == 0
    assert len(client.calls) == 1

    resolved = second_instance.dispatch(_snapshot())
    assert resolved["resolved"] == 1 and resolved["sent"] == 0
    assert len(client.calls) == 2
    recovery = json.loads(client.calls[1]["content"])
    assert recovery["event"] == "resolved"
    assert recovery["code"] == "task_failure_rate_high"
    row = db.fetchone("SELECT status, next_attempt_at FROM alert_notification WHERE alert_code = ?", ("task_failure_rate_high",))
    assert row["status"] == "resolved" and row["next_attempt_at"] is None
    assert second_instance.dispatch(_snapshot())["skipped"] == 0
    assert len(client.calls) == 2
    actions = [item["action"] for item in db.fetchall("SELECT action FROM audit_log WHERE action LIKE 'alert.notification.%'")]
    assert set(actions) == {"alert.notification.sent", "alert.notification.resolved"}


def test_alert_notification_retries_exponentially_and_rejects_unsafe_target(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    client = FakeClient(status_code=503)
    service = AlertNotificationService(db, settings, http_client=client)
    first = service.dispatch(_snapshot(_alert("durable_queue_backlog_high")))
    assert first["failed"] == 1
    row = db.fetchone("SELECT status, attempts, last_error, next_attempt_at FROM alert_notification WHERE alert_code = ?", ("durable_queue_backlog_high",))
    assert row["status"] == "retrying" and row["attempts"] == 1
    assert row["last_error"] == "alert_delivery_http_503"
    assert row["next_attempt_at"] > iso_now()

    blocked = service.dispatch(_snapshot(_alert("durable_queue_backlog_high")))
    assert blocked["skipped"] == 1 and len(client.calls) == 1

    # Simulate the retry becoming due (no sleeping in tests).
    db.execute("UPDATE alert_notification SET next_attempt_at = ? WHERE alert_code = ?", ("2000-01-01T00:00:00+00:00", "durable_queue_backlog_high"))
    client.status_code = 200
    retried = service.dispatch(_snapshot(_alert("durable_queue_backlog_high")))
    assert retried["sent"] == 1
    assert len(client.calls) == 2
    row = db.fetchone("SELECT status, attempts FROM alert_notification WHERE alert_code = ?", ("durable_queue_backlog_high",))
    assert row["status"] == "notified" and row["attempts"] == 2

    unsafe_app = create_app(_settings(tmp_path / "unsafe", alert_webhook_url="http://169.254.169.254/latest/meta-data"))
    unsafe_service = unsafe_app.state.container.alert_notification_service
    unsafe_client = FakeClient()
    unsafe_service.http_client = unsafe_client
    blocked_result = unsafe_service.dispatch(_snapshot(_alert()))
    assert blocked_result["failed"] == 1
    assert unsafe_client.calls == []
    denied = unsafe_app.state.container.db.fetchone("SELECT last_error FROM alert_notification WHERE alert_code = 'task_failure_rate_high'")
    assert str(denied["last_error"]).startswith("alert_target_rejected:")


def test_admin_can_trigger_alert_dispatch_and_scheduler_registers_job(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path, scheduler_enabled=True))
    container = app.state.container
    fake = FakeClient()
    container.alert_notification_service.http_client = fake
    jobs = container.scheduler_service.list_jobs()
    assert any(job["job_type"] == "alerts.notify" for job in jobs)
    with TestClient(app) as client:
        response = client.post("/api/v1/admin/alerts/dispatch")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["enabled"] is True
        assert payload["requested_by"] == "user_demo"
        assert {"sent", "failed", "skipped", "resolved"} <= set(payload)
