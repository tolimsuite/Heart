from __future__ import annotations

import time
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "P0 异步生成契约：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"


def _settings(base: Path, **overrides) -> Settings:
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "async.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        task_engine="durable",
        queue_workers=1,
        task_retry_max=0,
        task_timeout_ms=5_000,
        task_poll_interval_ms=10,
        **overrides,
    )


def _wait_for_task(client: TestClient, task_id: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    task: dict = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}")
        assert response.status_code == 200, response.text
        task = response.json()
        if task["status"] in {"success", "partial", "failed", "timeout", "canceled"}:
            return task
        time.sleep(0.01)
    raise AssertionError(f"task did not reach a terminal state: {task}")


def test_async_generation_returns_202_and_completes_in_durable_worker(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        submitted = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "async_mode": True},
        )
        assert submitted.status_code == 202, submitted.text
        accepted = submitted.json()
        assert accepted["status"] == "queued"
        assert accepted["accepted"] is True
        assert accepted["execution_mode"] == "durable"
        assert accepted["poll_url"] == f"/api/v1/tasks/{accepted['task_id']}"

        task = _wait_for_task(client, accepted["task_id"])
        assert task["task_id"] == accepted["task_id"]
        assert task["status"] == "success"
        assert task["trace_id"] == accepted["trace_id"]
        assert task["output"]["status"] == "succeeded"
        assert task["output"]["task_id"] == accepted["task_id"]
        assert task["output"]["provider_input"]["raw_prompt_passthrough"] is False
        assert task["generation"]["task_id"] == accepted["task_id"]
        assert task["generation"]["status"] == "succeeded"

        event_types = {
            row["event_type"]
            for row in app.state.container.db.fetchall(
                "SELECT event_type FROM event_store WHERE task_id = ?",
                (accepted["task_id"],),
            )
        }
        assert {"task.created", "task.queued", "task.running", "task.succeeded", "generation.completed"}.issubset(event_types)
        outbox_rows = app.state.container.db.fetchall(
            "SELECT topic, status FROM outbox_message WHERE aggregate_id = ? ORDER BY created_at",
            (accepted["task_id"],),
        )
        assert len(outbox_rows) == 2
        assert all(row["topic"] == "event.publish" and row["status"] == "delivered" for row in outbox_rows)


def test_async_generation_idempotency_replays_accepted_response(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        payload = {"raw_prompt": PROMPT, "async_mode": True}
        headers = {"Idempotency-Key": "async-generation-p0"}
        first = client.post("/api/v1/generation/tasks", json=payload, headers=headers)
        second = client.post("/api/v1/generation/tasks", json=payload, headers=headers)
        assert first.status_code == 202, first.text
        assert second.status_code == 202, second.text
        assert first.json()["task_id"] == second.json()["task_id"]
        assert second.headers.get("Idempotency-Replayed") == "true"
        assert app.state.container.db.fetchone("SELECT COUNT(*) AS n FROM task_run")["n"] == 1
        task = _wait_for_task(client, first.json()["task_id"])
        assert task["status"] == "success"


def test_async_generation_can_cancel_queued_task(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        engine = app.state.container.task_engine
        engine.stop()
        engine.start = lambda: None
        submitted = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": PROMPT, "async_mode": True},
        )
        assert submitted.status_code == 202, submitted.text
        task_id = submitted.json()["task_id"]
        canceled = client.post(f"/api/v1/tasks/{task_id}/cancel")
        assert canceled.status_code == 200, canceled.text
        assert canceled.json()["canceled"] is True
        assert canceled.json()["status"] == "canceled"
        job = engine.get_job(task_id)
        assert job is not None and job["state"] == "canceled"


def test_async_generation_requires_durable_engine(client: TestClient) -> None:
    response = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": PROMPT, "async_mode": True},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "async_generation_unavailable"
    assert client.app.state.container.db.fetchone(
        "SELECT COUNT(*) AS n FROM task_run WHERE task_type = 'generation'"
    )["n"] == 0


def test_async_generation_enqueue_failure_rolls_back_task(tmp_path: Path) -> None:
    from app.capabilities.generation.orchestration.generation_jobs import GenerationJobService
    from app.core.contracts import GenerationTaskRequest

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        service: GenerationJobService = container.generation_job_service
        engine = container.task_engine
        engine.stop()

        def broken_enqueue(*args, **kwargs):
            raise RuntimeError("queue unavailable")

        engine.enqueue = broken_enqueue
        with pytest.raises(RuntimeError, match="queue unavailable"):
            service.submit(GenerationTaskRequest(raw_prompt=PROMPT, async_mode=True))
        db = container.db
        assert db.fetchone("SELECT COUNT(*) AS n FROM task_run")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) AS n FROM task_queue_job")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) AS n FROM outbox_message")["n"] == 0
        assert client.get("/health").status_code == 200
