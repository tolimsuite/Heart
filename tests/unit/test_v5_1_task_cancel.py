from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.capabilities.governance.events.canvas import CanvasSyncService
from app.capabilities.generation.orchestration.task_lifecycle_service import TaskLifecycleService
from app.capabilities.governance.security.rbac import required_permission, role_has_permission
from app.domain.errors import GatewayError, NotFoundError
from app.infrastructure.persistence.database import Database
from app.infrastructure.tasks.queue_engine import QueueTaskEngine
from app.infrastructure.tasks.task_engine import (
    SynchronousTaskEngine,
    TaskRepository,
    TaskState,
)
from app.core.observability.audit import AuditService


def _db_and_repo(tmp_path: Path):
    db = Database(tmp_path / "v5_1_cancel.sqlite")
    db.init_schema()
    return db, TaskRepository(db)


def _task(repo: TaskRepository, status: str = "queued", **input_extra) -> dict:
    input_data = {"trace_id": "trace_v5_queue"}
    input_data.update(input_extra)
    return repo.create(
        tenant_id="tenant_demo",
        user_id="user_demo",
        task_type="video_decompose",
        status=status,
        input_data=input_data,
    )


def _actions(db: Database, task_id: str) -> list[str]:
    return [
        row["action"]
        for row in db.fetchall(
            "SELECT action FROM audit_log WHERE resource_id = ? ORDER BY created_at",
            (task_id,),
        )
    ]


def _wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_cancel_queued_task_is_applied_and_worker_never_runs_it(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    audit = AuditService(db)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=0, task_timeout_ms=2_000, audit=audit,
        auto_start=False,
    )
    original_start = engine.start
    engine.start = lambda: None  # keep the submitted job queued for deterministic cancel
    ran: list[str] = []
    engine.submit(task["id"], lambda: ran.append("ran") or {"status": "success"})
    assert repo.get(task["id"])["status"] == "queued"

    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is True
    assert outcome["task"]["status"] == TaskState.CANCELED.value
    assert outcome["task"]["output_json"]["previous_status"] == "queued"
    assert outcome["task"]["finished_at"]

    engine.start = original_start
    engine.start()
    assert _wait_for(lambda: _actions(db, task["id"]).count("task.canceled") == 1)
    time.sleep(0.15)
    assert ran == []
    assert repo.get(task["id"])["status"] == "canceled"
    assert _actions(db, task["id"]).count("task.canceled") == 1
    assert "task.finished" not in _actions(db, task["id"])
    engine.stop()


def test_canceling_running_task_discards_late_success_result(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=0, task_timeout_ms=3_000,
        audit=AuditService(db), auto_start=False,
    )
    started = threading.Event()
    release = threading.Event()

    def run():
        started.set()
        release.wait(timeout=3)
        return {"status": "success", "should_not_persist": True}

    engine.submit(task["id"], run)
    assert started.wait(2)
    assert repo.get(task["id"])["status"] == "running"
    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is True
    assert outcome["task"]["status"] == "canceled"
    release.set()
    assert _wait_for(lambda: "task.canceled_result_discarded" in _actions(db, task["id"]))

    final = repo.get(task["id"])
    assert final["status"] == "canceled"
    assert final["status"] != "success"
    assert final["output_json"].get("should_not_persist") is None
    assert final["output_json"].get("canceled") is True
    actions = _actions(db, task["id"])
    assert "task.finished" not in actions
    assert "task.canceled" in actions
    engine.stop()


def test_canceling_running_task_discards_exception_and_does_not_retry(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=2, retry_backoff_ms=0, task_timeout_ms=3_000,
        audit=AuditService(db), auto_start=False,
    )
    started = threading.Event()
    release = threading.Event()
    attempts: list[int] = []

    def run():
        attempts.append(1)
        started.set()
        release.wait(timeout=3)
        raise RuntimeError("worker blew up after cancellation")

    engine.submit(task["id"], run)
    assert started.wait(2)
    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is True
    release.set()
    assert _wait_for(lambda: "task.canceled_result_discarded" in _actions(db, task["id"]))
    time.sleep(0.1)
    assert attempts == [1]
    assert repo.get(task["id"])["status"] == "canceled"
    actions = _actions(db, task["id"])
    assert "task.retry" not in actions
    assert "task.failed" not in actions
    engine.stop()


def test_canceling_running_task_discards_timeout(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=0, task_timeout_ms=30,
        audit=AuditService(db), auto_start=False,
    )
    started = threading.Event()
    release = threading.Event()

    def run():
        started.set()
        release.wait(timeout=3)
        return {"status": "success"}

    engine.submit(task["id"], run)
    assert started.wait(2)
    assert repo.get(task["id"])["status"] == "running"
    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is True
    time.sleep(0.15)  # let the worker timeout fire
    assert repo.get(task["id"])["status"] == "canceled"
    actions = _actions(db, task["id"])
    assert "task.timeout" not in actions
    assert "task.canceled_result_discarded" in actions
    release.set()
    engine.stop()


@pytest.mark.parametrize("status", ["success", "succeeded", "partial", "failed", "timeout", "canceled"])
def test_cancel_never_overwrites_terminal_status(tmp_path: Path, status: str) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo, status=status)
    engine = QueueTaskEngine(repo, workers=1, max_retries=0, auto_start=False)
    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is False
    assert repo.get(task["id"])["status"] == status
    assert repo.get(task["id"])["finished_at"] == task["finished_at"]


def test_repeated_cancel_is_idempotent_and_audits_once(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=0, audit=AuditService(db), auto_start=False,
    )
    first = engine.cancel_task(task["id"])
    second = engine.cancel_task(task["id"])
    assert first["applied"] is True and second["applied"] is False
    assert second["task"]["status"] == "canceled"
    assert _actions(db, task["id"]).count("task.canceled") == 1


def test_worker_completing_first_makes_cancel_not_applied(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    task = _task(repo)
    engine = QueueTaskEngine(
        repo, workers=1, max_retries=0, task_timeout_ms=2_000,
        audit=AuditService(db), auto_start=False,
    )
    engine.submit(task["id"], lambda: {"status": "succeeded", "value": 1})
    finished = engine.wait_for_task(task["id"], timeout=3)
    assert finished["status"] == "success"
    outcome = engine.cancel_task(task["id"])
    assert outcome["applied"] is False
    assert outcome["task"]["status"] == "success"
    assert outcome["task"]["output_json"]["value"] == 1
    assert "task.canceled" not in _actions(db, task["id"])
    engine.stop()


def test_task_lifecycle_service_tenant_state_and_rejection_semantics(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    audit = AuditService(db)
    engine = QueueTaskEngine(repo, workers=1, max_retries=0, audit=audit, auto_start=False)
    lifecycle = TaskLifecycleService(task_repository=repo, task_engine=engine, audit=audit)
    queued = _task(repo)

    with pytest.raises(NotFoundError):
        lifecycle.request_cancel("task_missing", tenant_id="tenant_demo")
    with pytest.raises(NotFoundError):
        lifecycle.request_cancel(queued["id"], tenant_id="tenant_other")
    assert repo.get(queued["id"])["status"] == "queued"

    changed = lifecycle.request_cancel(queued["id"], tenant_id="tenant_demo", user_id="user_demo")
    assert changed["changed"] is True
    assert changed["replayed"] is False
    assert changed["canceled"] is True
    assert changed["previous_status"] == "queued"
    assert changed["task"]["status"] == "canceled"

    replay = lifecycle.request_cancel(queued["id"], tenant_id="tenant_demo")
    assert replay["changed"] is False
    assert replay["replayed"] is True
    assert replay["previous_status"] == "canceled"
    assert _actions(db, queued["id"]).count("task.canceled") == 1

    terminal = _task(repo, status="success")
    with pytest.raises(GatewayError) as excinfo:
        lifecycle.request_cancel(terminal["id"], tenant_id="tenant_demo")
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "task_not_cancelable"
    assert excinfo.value.details.get("status") == "success"
    assert repo.get(terminal["id"])["status"] == "success"
    assert "task.cancel.rejected" in _actions(db, terminal["id"])


def test_task_lifecycle_service_explicitly_rejects_unsupported_sync_engine(tmp_path: Path) -> None:
    db, repo = _db_and_repo(tmp_path)
    audit = AuditService(db)
    lifecycle = TaskLifecycleService(
        task_repository=repo, task_engine=SynchronousTaskEngine(), audit=audit
    )
    pending = _task(repo, status="running")
    with pytest.raises(GatewayError) as excinfo:
        lifecycle.request_cancel(pending["id"], tenant_id="tenant_demo")
    assert excinfo.value.status_code == 409
    assert excinfo.value.code == "task_cancel_unsupported"
    assert excinfo.value.details.get("task_engine") == "synchronous"
    assert repo.get(pending["id"])["status"] == "running"
    assert "task.cancel.rejected" in _actions(db, pending["id"])


def test_task_cancel_rbac_permission_matrix() -> None:
    assert required_permission("POST", "/api/v1/tasks/task_123/cancel") == "task:cancel"
    assert required_permission("GET", "/api/v1/tasks/task_123") == "task:read"
    assert required_permission("GET", "/api/v1/tasks/task_123/audit") == "task:read"
    for role in ("owner", "admin", "editor"):
        assert role_has_permission(role, "task:cancel")
    for role in ("viewer", "auditor"):
        assert not role_has_permission(role, "task:cancel")


def test_canvas_sync_maps_task_canceled_and_respects_switch(tmp_path: Path) -> None:
    db = Database(tmp_path / "v5_1_canvas.sqlite")
    db.init_schema()
    event = {
        "event_type": "task.canceled",
        "tenant_id": "tenant_demo",
        "canvas_id": "canvas_demo",
        "task_id": "task_cancel_1",
        "event_id": "evt_cancel_1",
        "user_id": "user_demo",
        "payload": {"node_id": "node_cancel_1", "task_type": "video_decompose"},
    }
    enabled = CanvasSyncService(db=db, settings=SimpleNamespace(canvas_sync_enabled=True))
    result = enabled.handle_event(event)
    assert result is not None
    assert result["status"] == "canceled"
    assert result["node_status"] == "canceled"
    assert result["event_type"] == "task.canceled"
    rows = db.fetchall("SELECT tenant_id, canvas_id, node_id, status, event_type FROM canvas_node_status")
    assert rows == [{
        "tenant_id": "tenant_demo",
        "canvas_id": "canvas_demo",
        "node_id": "node_cancel_1",
        "status": "canceled",
        "event_type": "task.canceled",
    }]

    disabled = CanvasSyncService(db=db, settings=SimpleNamespace(canvas_sync_enabled=False))
    assert disabled.handle_event({**event, "task_id": "task_cancel_2", "event_id": "evt_cancel_2"}) is None
    assert db.fetchone("SELECT COUNT(*) AS n FROM canvas_node_status")["n"] == 1

