from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.config.preflight import evaluate_production_preflight
from app.domain.ids import iso_now
from app.infrastructure.persistence.database import Database
from app.infrastructure.tasks.durable_queue_engine import DurableQueueTaskEngine
from app.infrastructure.tasks.task_engine import TaskRepository, TaskState
from app.core.main import create_app
from app.core.observability.audit import AuditService


def _repo(tmp_path: Path, name: str = "durable.sqlite") -> tuple[Database, TaskRepository]:
    db = Database(tmp_path / name)
    db.init_schema()
    return db, TaskRepository(db)


def _task(repo: TaskRepository, task_type: str = "video_decompose", status: str = "queued") -> dict:
    return repo.create(
        tenant_id="tenant_demo",
        user_id="user_demo",
        task_type=task_type,
        status=status,
        input_data={"trace_id": "trace_durable"},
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


def test_durable_queue_persists_and_new_engine_resumes_queued_job(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    task = _task(repo, "demo_job")
    engine1 = DurableQueueTaskEngine(repo, db=db, auto_start=False, max_retries=0)
    accepted = engine1.enqueue(task["id"], "demo_job", {"answer": 42})
    assert accepted["status"] == "queued"
    assert accepted["execution_mode"] == "durable"
    job = engine1.get_job(task["id"])
    assert job is not None and job["state"] == "queued"
    assert job["payload"] == {"answer": 42}

    seen: dict[str, object] = {}
    engine2 = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=0,
        task_timeout_ms=1_000, poll_interval_ms=20,
    )

    def handler(task_row: dict, payload: dict) -> dict:
        seen["task_id"] = task_row["id"]
        seen["payload"] = payload
        return {"status": "succeeded", "answer": payload["answer"]}

    engine2.register_handler("demo_job", handler)
    finished = engine2.wait_for_task(task["id"], timeout=3)
    assert finished["status"] == TaskState.SUCCESS.value
    assert finished["output_json"]["answer"] == 42
    assert seen == {"task_id": task["id"], "payload": {"answer": 42}}
    assert _wait_for(lambda: (engine2.get_job(task["id"]) or {}).get("state") == "completed")
    job = engine2.get_job(task["id"])
    assert job is not None and job["state"] == "completed" and job["attempts"] == 1
    assert job["lease_owner"] is None and job["lease_expires_at"] is None
    engine2.stop()


def test_two_durable_workers_do_not_execute_same_job_twice(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    task = _task(repo, "slow_job")
    lock = threading.Lock()
    calls: list[str] = []

    def handler(task_row: dict, payload: dict) -> dict:
        with lock:
            calls.append(task_row["id"])
        time.sleep(0.15)
        return {"status": "success"}

    engine1 = DurableQueueTaskEngine(repo, db=db, auto_start=False, poll_interval_ms=10, task_timeout_ms=2_000)
    engine2 = DurableQueueTaskEngine(repo, db=db, auto_start=False, poll_interval_ms=10, task_timeout_ms=2_000)
    engine1.register_handler("slow_job", handler)
    engine2.register_handler("slow_job", handler)
    engine1.enqueue(task["id"], "slow_job", {})
    engine1.start()
    engine2.start()
    try:
        finished = engine1.wait_for_task(task["id"], timeout=4)
        assert finished["status"] == TaskState.SUCCESS.value
        assert calls == [task["id"]]
        assert engine1.get_job(task["id"])["attempts"] == 1
    finally:
        engine1.stop()
        engine2.stop()


def test_durable_queue_retries_transient_error_then_succeeds_or_fails(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    audit = AuditService(db)
    attempts: list[int] = []

    def flaky(task_row: dict, payload: dict) -> dict:
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise RuntimeError("transient")
        return {"status": "succeeded", "attempt": len(attempts)}

    task = _task(repo, "flaky_job")
    engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=1, retry_backoff_ms=0,
        poll_interval_ms=10, task_timeout_ms=1_000, audit=audit,
    )
    engine.register_handler("flaky_job", flaky)
    engine.enqueue(task["id"], "flaky_job", {})
    try:
        finished = engine.wait_for_task(task["id"], timeout=4)
        assert finished["status"] == TaskState.SUCCESS.value
        assert finished["output_json"]["attempt"] == 2
        assert attempts == [1, 2]
        assert _wait_for(lambda: "task.finished" in _actions(db, task["id"]))
        actions = _actions(db, task["id"])
        assert "task.retry" in actions and "task.finished" in actions
    finally:
        engine.stop()

    failed_task = _task(repo, "always_fail_job")
    always_engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=0, poll_interval_ms=10,
        task_timeout_ms=1_000, audit=audit,
    )

    def always_fail(task_row: dict, payload: dict) -> dict:
        raise RuntimeError("permanent")

    always_engine.register_handler("always_fail_job", always_fail)
    always_engine.enqueue(failed_task["id"], "always_fail_job", {})
    try:
        failed = always_engine.wait_for_task(failed_task["id"], timeout=3)
        assert failed["status"] == TaskState.FAILED.value
        assert failed["output_json"]["failure_detail"]["code"] == "task_worker_error"
        assert _wait_for(lambda: "task.failed" in _actions(db, failed_task["id"]))
    finally:
        always_engine.stop()


def test_durable_queue_timeout_is_terminal_and_not_retried(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    task = _task(repo, "slow_timeout_job")
    started = threading.Event()
    release = threading.Event()
    attempts: list[str] = []

    def slow(task_row: dict, payload: dict) -> dict:
        attempts.append(task_row["id"])
        started.set()
        release.wait(timeout=2)
        return {"status": "success"}

    engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=2, poll_interval_ms=10,
        task_timeout_ms=30, audit=AuditService(db),
    )
    engine.register_handler("slow_timeout_job", slow)
    engine.enqueue(task["id"], "slow_timeout_job", {})
    try:
        finished = engine.wait_for_task(task["id"], timeout=3)
        assert finished["status"] == TaskState.TIMEOUT.value
        assert len(attempts) == 1
        assert _wait_for(lambda: "task.timeout" in _actions(db, task["id"]))
    finally:
        release.set()
        engine.stop()


def test_expired_durable_lease_is_reclaimed_and_exhaustion_fails(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    audit = AuditService(db)
    task = _task(repo, "reclaim_job")
    initial = DurableQueueTaskEngine(repo, db=db, auto_start=False, max_retries=1)
    initial.enqueue(task["id"], "reclaim_job", {"value": 7})
    assert initial.get_job(task["id"]) is not None
    db.execute(
        "UPDATE task_queue_job SET state = 'leased', lease_owner = 'dead-worker', "
        "lease_expires_at = '2000-01-01T00:00:00.000+00:00', attempts = 1, available_at = NULL "
        "WHERE task_id = ?",
        (task["id"],),
    )
    repo.update(task["id"], status="running", started=True)

    seen: list[str] = []
    engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=1, poll_interval_ms=10,
        task_timeout_ms=1_000, audit=audit,
    )

    def handler(task_row: dict, payload: dict) -> dict:
        seen.append(task_row["id"])
        return {"status": "succeeded", "value": payload["value"]}

    engine.register_handler("reclaim_job", handler)
    try:
        finished = engine.wait_for_task(task["id"], timeout=3)
        assert finished["status"] == TaskState.SUCCESS.value
        assert finished["output_json"]["value"] == 7
        assert seen == [task["id"]]
        assert _wait_for(lambda: (engine.get_job(task["id"]) or {}).get("state") == "completed")
        reclaimed = engine.get_job(task["id"])
        assert reclaimed["attempts"] == 2 and reclaimed["state"] == "completed"

        exhausted_task = _task(repo, "reclaim_job", status="running")
        exhausted_now = iso_now()
        db.execute(
            "INSERT INTO task_queue_job (task_id, job_type, payload_json, state, "
            "attempts, max_attempts, available_at, lease_owner, lease_expires_at, "
            "last_error, created_at, updated_at) "
            "VALUES (?, 'reclaim_job', '{\"value\": 8}', 'leased', 2, 2, NULL, "
            "'dead-worker', '2000-01-01T00:00:00.000+00:00', NULL, ?, ?)",
            (exhausted_task["id"], exhausted_now, exhausted_now),
        )
        failed = engine.wait_for_task(exhausted_task["id"], timeout=3)
        assert failed["status"] == TaskState.FAILED.value
        assert _wait_for(lambda: "task.lease_expired" in _actions(db, exhausted_task["id"]))
        assert seen == [task["id"]]
    finally:
        engine.stop()


def test_durable_queue_cancels_queued_and_running_without_overwriting_result(tmp_path: Path) -> None:
    db, repo = _repo(tmp_path)
    audit = AuditService(db)
    task = _task(repo, "cancel_job")
    ran: list[str] = []

    def handler(task_row: dict, payload: dict) -> dict:
        ran.append(task_row["id"])
        return {"status": "success"}

    queued_engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=False, max_retries=0, audit=audit,
    )
    queued_engine.register_handler("cancel_job", handler)
    queued_engine.enqueue(task["id"], "cancel_job", {})
    outcome = queued_engine.cancel_task(task["id"])
    assert outcome["applied"] is True
    assert outcome["task"]["status"] == TaskState.CANCELED.value
    assert queued_engine.get_job(task["id"])["state"] == "canceled"
    queued_engine.start()
    time.sleep(0.1)
    queued_engine.stop()
    assert ran == []

    running_task = _task(repo, "cancel_job")
    started = threading.Event()
    release = threading.Event()

    def blocking(task_row: dict, payload: dict) -> dict:
        started.set()
        release.wait(timeout=3)
        return {"status": "success", "should_not_persist": True}

    running_engine = DurableQueueTaskEngine(
        repo, db=db, auto_start=True, max_retries=0, poll_interval_ms=10,
        task_timeout_ms=3_000, audit=audit,
    )
    running_engine.register_handler("cancel_job", blocking)
    running_engine.enqueue(running_task["id"], "cancel_job", {})
    try:
        assert started.wait(3)
        outcome = running_engine.cancel_task(running_task["id"])
        assert outcome["applied"] is True
        assert outcome["task"]["status"] == TaskState.CANCELED.value
        release.set()
        assert _wait_for(lambda: "task.canceled_result_discarded" in _actions(db, running_task["id"]))
        final = repo.get(running_task["id"])
        assert final["status"] == TaskState.CANCELED.value
        assert final["output_json"].get("should_not_persist") is None
        assert "task.finished" not in _actions(db, running_task["id"])
    finally:
        release.set()
        running_engine.stop()


def test_durable_video_decompose_api_uses_persistent_jobs_and_recursion(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    settings = Settings(
        base_dir=root,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "durable.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=root / "configs" / "harness",
        task_engine="durable",
        queue_workers=1,
        task_lease_seconds=2,
        task_poll_interval_ms=20,
        task_timeout_ms=10_000,
    )
    app = create_app(settings)
    engine = app.state.container.task_engine
    assert isinstance(engine, DurableQueueTaskEngine)
    with TestClient(app) as client:
        video = client.post("/api/v1/videos", json={"uri": "mock://durable/api.mp4"})
        assert video.status_code == 200, video.text
        submitted = client.post(
            "/api/v1/decompose-tasks",
            json={
                "video_id": video.json()["video_id"],
                "idempotency_key": "durable-api-root",
                "options": {"recursive": True, "max_depth": 1},
            },
        )
        assert submitted.status_code == 200, submitted.text
        body = submitted.json()
        assert body["status"] == "queued"
        assert body["result"]["execution_mode"] == "durable"
        parent = engine.wait_for_task(body["task_id"], timeout=8)
        assert parent["status"] == TaskState.SUCCESS.value
        assert parent["output_json"]["counts"]["segments"] >= 4
        assert _wait_for(lambda: (engine.get_job(body["task_id"]) or {}).get("state") == "completed")
        child_ids = parent["output_json"].get("child_task_ids") or []
        assert child_ids
        for child_id in child_ids:
            child = engine.wait_for_task(child_id, timeout=8)
            assert child["status"] in {"success", "partial"}
            job = engine.get_job(child_id)
            assert _wait_for(lambda child_id=child_id: (engine.get_job(child_id) or {}).get("state") == "completed")
        assert engine.get_job(body["task_id"])["state"] == "completed"
    engine.stop()


def test_durable_settings_defaults_and_preflight_warning(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    base = Settings(
        base_dir=root,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "d.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=root / "configs" / "harness",
        task_engine="durable",
    )
    assert base.task_engine == "durable"
    assert base.task_lease_seconds == 120
    assert base.task_poll_interval_ms == 200
    durable_warnings = {item.code for item in evaluate_production_preflight(base).warnings}
    assert "synchronous_task_engine" not in durable_warnings
    sync_warnings = {
        item.code
        for item in evaluate_production_preflight(replace(base, task_engine="synchronous")).warnings
    }
    assert "synchronous_task_engine" in sync_warnings
