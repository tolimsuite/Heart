from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities.governance.events.outbox import OutboxService
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.postgres import PostgresDatabase


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "tx-outbox.sqlite")
    db.init_schema()
    return db


def test_sqlite_transaction_commits_and_rolls_back_multiple_writes(tmp_path: Path) -> None:
    db = _db(tmp_path)
    with db.transaction():
        db.execute("INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)", ("t_commit", "Commit", "2026-01-01"))
        db.execute("INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)", ("t_commit_2", "Commit2", "2026-01-01"))
        rows = db.fetchall("SELECT id FROM tenant ORDER BY id")
        assert [row["id"] for row in rows] == ["t_commit", "t_commit_2"]
    assert db.fetchone("SELECT id FROM tenant WHERE id = ?", ("t_commit",)) is not None

    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)", ("t_rollback", "Rollback", "2026-01-01"))
            db.execute("INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)", ("t_rollback_2", "Rollback2", "2026-01-01"))
            raise RuntimeError("boom")
    assert db.fetchone("SELECT id FROM tenant WHERE id LIKE 't_rollback%'") is None


class _PgCursor:
    rowcount = 1

    def fetchone(self):
        return None

    def fetchall(self):
        return []


class _PgConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql: str, params=()):
        self.calls.append((sql, tuple(params)))
        return _PgCursor()

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


def test_postgres_transaction_uses_single_connection_and_commits_once(tmp_path: Path) -> None:
    conn = _PgConn()
    db = PostgresDatabase(
        "postgresql://example/test",
        connect_factory=lambda url, timeout: conn,
    )
    with db.transaction():
        db.execute("INSERT OR IGNORE INTO task_run (id) VALUES (?)", ("t1",))
        db.execute("INSERT OR IGNORE INTO task_run (id) VALUES (?)", ("t2",))
    assert conn.commits == 1
    assert conn.closed is True

    with pytest.raises(RuntimeError):
        with db.transaction():
            db.execute("INSERT OR IGNORE INTO task_run (id) VALUES (?)", ("t3",))
            raise RuntimeError("boom")
    assert conn.rollbacks == 1


def test_outbox_enqueue_is_idempotent_and_delivery_is_leased(tmp_path: Path) -> None:
    db = _db(tmp_path)
    outbox = OutboxService(db)
    first = outbox.enqueue(
        tenant_id="tenant_a",
        topic="generation.completed",
        payload={"task_id": "task_1"},
        aggregate_type="task",
        aggregate_id="task_1",
        idempotency_key="task_1:completed",
    )
    second = outbox.enqueue(
        tenant_id="tenant_a",
        topic="generation.completed",
        payload={"task_id": "task_1"},
        idempotency_key="task_1:completed",
    )
    assert first["id"] == second["id"]
    assert first["created"] is True and second["created"] is False
    assert len(outbox.list_messages(tenant_id="tenant_a")) == 1

    claimed = outbox.claim(limit=10, lease_seconds=60)
    assert len(claimed) == 1 and claimed[0]["attempts"] == 1
    assert claimed[0]["status"] == "processing"
    assert outbox.claim(limit=10, lease_seconds=60) == []

    db.execute(
        "UPDATE outbox_message SET lease_expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", claimed[0]["id"]),
    )
    reclaimed = outbox.claim(limit=10, lease_seconds=60)
    assert len(reclaimed) == 1 and reclaimed[0]["attempts"] == 2
    assert outbox.ack(str(reclaimed[0]["id"]), str(reclaimed[0]["lease_owner"])) is True
    delivered = outbox.get(str(reclaimed[0]["id"]))
    assert delivered is not None and delivered["status"] == "delivered" and delivered["delivered_at"]


def test_outbox_dispatch_retries_then_marks_failed(tmp_path: Path) -> None:
    db = _db(tmp_path)
    outbox = OutboxService(db)
    message = outbox.enqueue(
        tenant_id="tenant_a",
        topic="memory.project",
        payload={"memory_id": "m1"},
        max_attempts=2,
    )
    calls: list[str] = []

    def handler(item: dict) -> None:
        calls.append(item["id"])
        raise RuntimeError("downstream unavailable")

    first = outbox.dispatch_pending({"memory.project": handler}, backoff_seconds=0)
    assert first == {"claimed": 1, "delivered": 0, "failed": 0}
    assert outbox.get(message["id"])["status"] == "pending"
    second = outbox.dispatch_pending({"memory.project": handler}, backoff_seconds=0)
    assert second == {"claimed": 1, "delivered": 0, "failed": 1}
    failed = outbox.get(message["id"])
    assert failed is not None and failed["status"] == "failed"
    assert "downstream unavailable" in failed["last_error"]
    assert calls == [message["id"], message["id"]]

    ok = outbox.enqueue(tenant_id="tenant_a", topic="event.publish", payload={"x": 1})
    seen: list[dict] = []
    done = outbox.dispatch_pending({"event.publish": lambda item: seen.append(item["payload"])})
    assert done == {"claimed": 1, "delivered": 1, "failed": 0}
    assert seen == [{"x": 1}]
    assert outbox.get(ok["id"])["status"] == "delivered"


def test_outbox_worker_background_loop_delivers_messages(tmp_path: Path) -> None:
    import time
    from app.capabilities.governance.events.outbox import OutboxWorker

    db = _db(tmp_path)
    outbox = OutboxService(db)
    seen: list[str] = []
    message = outbox.enqueue(tenant_id="tenant_a", topic="demo.topic", payload={"v": 1})
    worker = OutboxWorker(
        outbox,
        {"demo.topic": lambda item: seen.append(item["id"])},
        poll_interval_seconds=0.05,
    )
    worker.start()
    deadline = time.monotonic() + 2.0
    try:
        while time.monotonic() < deadline:
            current = outbox.get(message["id"])
            if current is not None and current["status"] == "delivered":
                break
            time.sleep(0.01)
    finally:
        worker.stop()
    assert seen == [message["id"]]
    delivered = outbox.get(message["id"])
    assert delivered is not None and delivered["status"] == "delivered"
