from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from app.capabilities.governance.events.bus import EventBusService
from app.capabilities.governance.events.webhooks import WebhookDeliveryWorker, WebhookService
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


class _FakeResponse:
    status_code = 200


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def post(self, url, *, content, headers, timeout):
        self.calls.append({"url": url, "headers": headers, "content": content})
        return _FakeResponse()


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "webhook.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        webhook_enabled=True,
        webhook_async_delivery_enabled=True,
        webhook_signing_secret="unit-secret",
        webhook_max_retries=0,
    )


def test_async_webhook_publish_only_enqueues_and_worker_delivers(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    client = _FakeClient()
    service = WebhookService(db, settings, http_client=client)
    bus = EventBusService(db, settings)
    bus.attach_webhook_service(service)
    subscription = service.create_subscription(
        tenant_id="tenant_a",
        url="http://127.0.0.1:9999/hook",
        event_types=["memory.written"],
    )
    event = bus.publish("memory.written", tenant_id="tenant_a", payload={"memory_id": "m1"})
    assert event is not None
    assert client.calls == []
    delivery = db.fetchone("SELECT * FROM event_delivery WHERE event_id = ?", (event["event_id"],))
    assert delivery is not None and delivery["status"] == "pending"
    worker = WebhookDeliveryWorker(service, poll_interval_seconds=0.05)
    result = worker.run_once()
    assert result == {"processed": 1, "succeeded": 1, "failed": 0}
    assert len(client.calls) == 1
    assert client.calls[0]["url"] == "http://127.0.0.1:9999/hook"
    after = db.fetchone("SELECT * FROM event_delivery WHERE event_id = ?", (event["event_id"],))
    assert after["status"] == "success"
    assert worker.run_once() == {"processed": 0, "succeeded": 0, "failed": 0}


def test_sync_webhook_default_still_delivers_inline(tmp_path: Path) -> None:
    settings = replace(_settings(tmp_path), webhook_async_delivery_enabled=False)
    db = Database(settings.db_path)
    db.init_schema()
    client = _FakeClient()
    service = WebhookService(db, settings, http_client=client)
    service.create_subscription(
        tenant_id="tenant_a",
        url="http://127.0.0.1:9999/hook",
        event_types=["memory.written"],
    )
    results = service.deliver_event({"event_id": "evt_1", "tenant_id": "tenant_a", "event_type": "memory.written", "payload": {}})
    assert len(results) == 1 and results[0]["status"] == "success"
    assert len(client.calls) == 1

def test_pending_webhook_delivery_claim_is_leased_and_reclaimable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    service = WebhookService(db, settings, http_client=_FakeClient())
    service.create_subscription(
        tenant_id="tenant_a",
        url="http://127.0.0.1:9999/hook",
        event_types=["memory.written"],
    )
    service.deliver_event(
        {"event_id": "evt_lease_1", "tenant_id": "tenant_a", "event_type": "memory.written", "payload": {}}
    )
    first = service._claim_pending_deliveries(limit=10, lease_seconds=60)
    assert len(first) == 1
    assert first[0]["status"] == "dispatching"
    assert first[0]["lease_owner"]
    assert service._claim_pending_deliveries(limit=10, lease_seconds=60) == []
    db.execute(
        "UPDATE event_delivery SET lease_expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", first[0]["id"]),
    )
    reclaimed = service._claim_pending_deliveries(limit=10, lease_seconds=60)
    assert len(reclaimed) == 1 and reclaimed[0]["id"] == first[0]["id"]
