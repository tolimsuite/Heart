from __future__ import annotations

from pathlib import Path

from app.capabilities.governance.events.broker import EventBrokerPublisher
from app.capabilities.governance.events.bus import sanitize_event_payload
from app.capabilities.governance.events.webhooks import WebhookService
from app.core.config.settings import Settings
from app.domain.models.events import EVENT_TYPES, EventEnvelope
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        base_dir=ROOT,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    values.update(overrides)
    return Settings(**values)


def test_v42_settings_and_event_envelope(monkeypatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert settings.event_bus_backend == "local"
    assert settings.event_bus_enabled is True
    assert settings.webhook_enabled is False
    assert settings.webhook_signing_secret is None
    assert settings.webhook_timeout_ms == 5000
    assert settings.webhook_max_retries == 3
    assert settings.webhook_retry_backoff_ms == 500
    assert settings.dlq_enabled is True
    assert settings.canvas_sync_enabled is False
    monkeypatch.setenv("MEMORY_GATEWAY_EVENT_BUS_BACKEND", "kafka")
    monkeypatch.setenv("MEMORY_GATEWAY_EVENT_BUS_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("MEMORY_GATEWAY_WEBHOOK_SIGNING_SECRET", "unit-secret")
    monkeypatch.setenv("MEMORY_GATEWAY_WEBHOOK_TIMEOUT_MS", "1234")
    monkeypatch.setenv("MEMORY_GATEWAY_WEBHOOK_MAX_RETRIES", "5")
    monkeypatch.setenv("MEMORY_GATEWAY_WEBHOOK_RETRY_BACKOFF_MS", "7")
    monkeypatch.setenv("MEMORY_GATEWAY_DLQ_ENABLED", "false")
    monkeypatch.setenv("MEMORY_GATEWAY_CANVAS_SYNC_ENABLED", "true")
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "kafka:9092")
    from app.core.config.settings import get_settings

    get_settings.cache_clear()
    try:
        parsed = get_settings()
        assert parsed.event_bus_backend == "kafka"
        assert parsed.event_bus_enabled is False
        assert parsed.webhook_enabled is True
        assert parsed.webhook_signing_secret == "unit-secret"
        assert parsed.webhook_timeout_ms == 1234
        assert parsed.webhook_max_retries == 5
        assert parsed.webhook_retry_backoff_ms == 7
        assert parsed.dlq_enabled is False
        assert parsed.canvas_sync_enabled is True
        assert parsed.kafka_bootstrap_servers == "kafka:9092"
    finally:
        get_settings.cache_clear()

    assert {
        "task.created",
        "task.queued",
        "task.running",
        "task.succeeded",
        "task.partial",
        "task.failed",
        "task.timeout",
        "generation.completed",
        "generation.quality_failed",
        "video.decompose.completed",
        "video.version_diff.completed",
        "memory.written",
        "memory.quarantined",
        "memory.promoted",
        "memory.revoked",
        "memory.forgotten",
        "dedup.suspected",
        "dedup.reviewed",
        "quality.review.required",
        "quality.reviewed",
        "provider.callback.received",
        "eval.offline.completed",
        "shadow.eval.recorded",
    }.issubset(set(EVENT_TYPES))
    envelope = EventEnvelope(
        event_id="evt_1",
        event_type="memory.written",
        tenant_id="tenant_a",
        timestamp="2026-01-01T00:00:00Z",
        payload={"memory_id": "mem_1"},
    )
    data = envelope.model_dump()
    for field in (
        "event_id", "event_type", "event_version", "tenant_id", "user_id",
        "project_id", "canvas_id", "task_id", "trace_id", "timestamp",
        "payload", "idempotency_key", "source",
    ):
        assert field in data
    assert data["event_version"] == "1"


def test_sanitize_event_payload_drops_sensitive_keys() -> None:
    payload = {
        "raw_prompt": "secret prompt",
        "api_key": "mgw_secret",
        "nested": {"authorization": "Bearer x", "token": "t", "ok": "value"},
        "items": [{"secret": "x", "name": "safe"}],
        "title": "safe title",
    }
    cleaned = sanitize_event_payload(payload)
    assert "raw_prompt" not in cleaned
    assert "api_key" not in cleaned
    assert "authorization" not in cleaned["nested"]
    assert "token" not in cleaned["nested"]
    assert cleaned["nested"]["ok"] == "value"
    assert cleaned["items"][0] == {"name": "safe"}
    assert cleaned["title"] == "safe title"


def test_broker_optional_backends_fallback_degraded(tmp_path: Path) -> None:
    cases = {
        "redis": "missing_config:redis",
        "kafka": "missing_config:kafka",
        "rabbitmq": "missing_config:rabbitmq",
        "nats": "missing_config:nats",
    }
    for backend, reason in cases.items():
        settings = _settings(
            tmp_path / backend,
            event_bus_backend=backend,
            redis_url=None,
            kafka_bootstrap_servers=None,
            rabbitmq_url=None,
            nats_url=None,
        )
        publisher = EventBrokerPublisher(settings)
        assert publisher.degraded is True
        assert publisher.available is False
        assert publisher.backend == "local"
        assert publisher.degradation_reason == reason
        ok, error = publisher.publish({"event_id": "e"})
        assert ok is False
        assert error == reason

    unsupported = EventBrokerPublisher(
        _settings(tmp_path / "bad", event_bus_backend="unknown")
    )
    assert unsupported.degraded is True
    assert "unsupported_event_bus_backend" in (unsupported.degradation_reason or "")


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class _FakeClient:
    def __init__(self, statuses: list[int]) -> None:
        self.statuses = list(statuses)
        self.calls: list[dict] = []

    def post(self, url, content=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "content": content, "headers": dict(headers or {}), "timeout": timeout}
        )
        status = self.statuses.pop(0) if self.statuses else 200
        return _Response(status)


def test_webhook_hmac_and_retry_backoff_unit(tmp_path: Path) -> None:
    import hashlib
    import hmac
    import json

    db = Database(tmp_path / "webhooks.sqlite")
    db.init_schema()
    secret = "unit-webhook-secret"
    settings = _settings(
        tmp_path,
        webhook_enabled=True,
        webhook_signing_secret=secret,
        webhook_max_retries=1,
        webhook_retry_backoff_ms=0,
        webhook_timeout_ms=100,
    )
    client = _FakeClient([500, 200])
    service = WebhookService(db, settings, http_client=client, sleep_fn=lambda _: None)
    sub = service.create_subscription(
        tenant_id="tenant_a",
        url="http://127.0.0.1:12345/hook",
        event_types=["memory.written"],
        secret_ref="env:UNIT_SECRET_REF",
    )
    row = db.fetchone("SELECT * FROM webhook_subscription WHERE id = ?", (sub["id"],))
    assert secret not in json.dumps(dict(row))
    assert row["secret_ref"] == "env:UNIT_SECRET_REF"
    event = {
        "event_id": "evt_1",
        "event_type": "memory.written",
        "event_version": "1",
        "tenant_id": "tenant_a",
        "timestamp": "2026-01-01T00:00:00Z",
        "payload": {"memory_id": "mem_1"},
        "trace_id": "trace_1",
    }
    results = service.deliver_event(event)
    assert len(results) == 1
    assert results[0]["status"] == "success"
    assert results[0]["attempts"] == 2
    assert len(client.calls) == 2
    headers = client.calls[-1]["headers"]
    body = client.calls[-1]["content"]
    sig = headers["X-Memory-Gateway-Signature"]
    timestamp = headers["X-Memory-Gateway-Timestamp"]
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    assert sig == expected
    assert headers["X-Memory-Gateway-Event-Id"] == "evt_1"
    assert secret.encode() not in body
    audits = db.fetchall("SELECT detail_json FROM audit_log")
    assert secret not in json.dumps(audits)
