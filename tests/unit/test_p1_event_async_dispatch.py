from __future__ import annotations

from pathlib import Path

from app.capabilities.governance.events.bus import EventBusService
from app.capabilities.governance.events.outbox import OutboxService
from app.core.config.settings import Settings
from app.infrastructure.persistence.database import Database


ROOT = Path(__file__).resolve().parents[2]


def test_event_bus_async_dispatch_enqueues_outbox_and_consumer_runs_in_worker(tmp_path: Path) -> None:
    data = tmp_path / "data"
    settings = Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "events.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        event_bus_async_dispatch_enabled=True,
    )
    db = Database(settings.db_path)
    db.init_schema()
    bus = EventBusService(db, settings)
    outbox = OutboxService(db)
    bus.attach_outbox_service(outbox)
    seen: list[str] = []
    bus.subscribe(["demo.event"], "unit-consumer", lambda event: seen.append(event["event_id"]))
    event = bus.publish("demo.event", tenant_id="tenant_a", payload={"value": 1})
    assert event is not None
    assert seen == []
    messages = outbox.list_messages(tenant_id="tenant_a", status="pending")
    assert len(messages) == 1 and messages[0]["topic"] == "event.dispatch"

    def dispatch(message: dict) -> None:
        payload = message["payload"]
        bus.dispatch_event(payload["event_id"], tenant_id=payload["tenant_id"])

    result = outbox.dispatch_pending({"event.dispatch": dispatch})
    assert result == {"claimed": 1, "delivered": 1, "failed": 0}
    assert seen == [event["event_id"]]
    assert outbox.list_messages(tenant_id="tenant_a", status="delivered")
    assert db.fetchone("SELECT status FROM event_store WHERE id = ?", (event["event_id"],))["status"] == "dispatched"


def test_event_bus_default_async_switch_off_stays_synchronous(tmp_path: Path) -> None:
    data = tmp_path / "data"
    settings = Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "events.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    db = Database(settings.db_path)
    db.init_schema()
    bus = EventBusService(db, settings)
    outbox = OutboxService(db)
    bus.attach_outbox_service(outbox)
    seen: list[str] = []
    bus.subscribe(["demo.event"], "unit-consumer", lambda event: seen.append(event["event_id"]))
    event = bus.publish("demo.event", tenant_id="tenant_a", payload={})
    assert event is not None and seen == [event["event_id"]]
    assert outbox.list_messages(tenant_id="tenant_a") == []
