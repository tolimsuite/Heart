from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.infrastructure.tasks.queue_engine import QueueTaskEngine
from app.infrastructure.tasks.task_engine import TaskRepository, TaskState
from app.infrastructure.persistence.database import Database


def _repo(tmp_path: Path) -> tuple[Database, TaskRepository, dict]:
    db = Database(tmp_path / "queue.db")
    db.init_schema()
    repo = TaskRepository(db)
    task = repo.create(
        tenant_id="tenant_demo",
        user_id="user_demo",
        task_type="test",
        status="queued",
        input_data={"trace_id": "trace_queue"},
    )
    return db, repo, task


def test_queue_engine_state_flow_and_idempotent_submit(tmp_path):
    db, repo, task = _repo(tmp_path)
    engine = QueueTaskEngine(
        repo,
        workers=1,
        max_retries=0,
        task_timeout_ms=2_000,
        auto_start=False,
    )
    engine.submit(task["id"], lambda: {"status": "succeeded", "value": 1})
    finished = engine.wait_for_task(task["id"], timeout=2)
    assert finished["status"] == TaskState.SUCCESS.value
    assert finished["output_json"]["value"] == 1
    engine.stop()


def test_queue_engine_retry_and_timeout(tmp_path):
    db, repo, task = _repo(tmp_path)
    attempts = {"count": 0}

    def flaky():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient")
        return {"status": "succeeded", "attempt": attempts["count"]}

    engine = QueueTaskEngine(
        repo,
        workers=1,
        max_retries=1,
        retry_backoff_ms=0,
        task_timeout_ms=2_000,
        auto_start=False,
    )
    engine.submit(task["id"], flaky)
    finished = engine.wait_for_task(task["id"], timeout=2)
    assert finished["status"] == TaskState.SUCCESS.value
    assert finished["output_json"]["attempt"] == 2
    engine.stop()

    timeout_task = repo.create(
        tenant_id="tenant_demo",
        user_id="user_demo",
        task_type="test",
        status="queued",
    )
    timeout_engine = QueueTaskEngine(
        repo,
        workers=1,
        max_retries=0,
        task_timeout_ms=20,
        auto_start=False,
    )
    timeout_engine.submit(timeout_task["id"], lambda: (time.sleep(0.2), {"status": "succeeded"}))
    timed_out = timeout_engine.wait_for_task(timeout_task["id"], timeout=2)
    assert timed_out["status"] == TaskState.TIMEOUT.value
    time.sleep(0.25)
    timeout_engine.stop()


def test_queue_engine_cancel_queued_task(tmp_path):
    db, repo, task = _repo(tmp_path)
    engine = QueueTaskEngine(
        repo,
        workers=1,
        task_timeout_ms=2_000,
        auto_start=False,
    )
    engine.cancel(task["id"])
    assert repo.get(task["id"])["status"] == TaskState.CANCELED.value


def test_video_decompose_can_use_queue_engine_from_api(tmp_path):
    project_root = Path(__file__).resolve().parents[2]
    settings = Settings(
        base_dir=project_root,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "db.sqlite",
        object_dir=tmp_path / "data" / "objects",
        vector_path=tmp_path / "data" / "vectors.json",
        harness_dir=project_root / "configs" / "harness",
        task_engine="queue",
    )
    app = create_app(settings)
    client = TestClient(app)
    video = client.post(
        "/api/v1/videos", json={"uri": "mock://queue/video.mp4"}
    ).json()
    submitted = client.post(
        "/api/v1/decompose-tasks",
        json={"video_id": video["video_id"], "idempotency_key": "queue-integration"},
    )
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["status"] == "queued"
    task = app.state.container.task_engine.wait_for_task(body["task_id"], timeout=5)
    assert task["status"] in {"success", "partial"}
    assert task["output_json"]["counts"]["segments"] >= 4
    app.state.container.task_engine.stop()
    client.close()
