from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.contracts import GenerationTaskRequest
from app.core.main import create_app
from app.domain.errors import GatewayError


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "P0 Worker 恢复：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"


def _settings(base: Path) -> Settings:
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "recovery.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        task_engine="durable",
        queue_workers=1,
        task_retry_max=0,
        task_timeout_ms=10_000,
        task_poll_interval_ms=10,
    )


def _wait(client: TestClient, task_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        if task["status"] in {"success", "partial", "failed", "timeout", "canceled"}:
            return task
        time.sleep(0.01)
    raise AssertionError("task did not finish")


def _submit_and_wait(client: TestClient) -> dict:
    submitted = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": PROMPT, "async_mode": True},
    )
    assert submitted.status_code == 202, submitted.text
    accepted = submitted.json()
    task = _wait(client, accepted["task_id"])
    assert task["status"] == "success", task
    return accepted


def _counts(db) -> dict:
    return {
        table: db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in (
            "generation_task",
            "prompt_enhancement_run",
            "memory_write_event",
            "memory_item",
        )
    }


def test_retry_reuses_completed_generation_result_without_new_side_effects(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        accepted = _submit_and_wait(client)
        container = app.state.container
        task_id = accepted["task_id"]
        db = container.db
        before = _counts(db)
        job = container.task_engine.get_job(task_id)
        payload = job["payload"]

        db.execute(
            "UPDATE task_run SET status = 'running', finished_at = NULL, error = NULL WHERE id = ?",
            (task_id,),
        )
        task = container.task_repository.get(task_id)
        result = container.generation_job_service.run_durable_job(task, payload)
        assert result["task_id"] == task_id
        assert result["status"] == "succeeded"
        assert _counts(db) == before
        recovered = db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'generation.async.recovered'"
        )
        assert recovered


def test_retry_after_memory_write_before_result_persist_does_not_duplicate_memory(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        accepted = _submit_and_wait(client)
        container = app.state.container
        task_id = accepted["task_id"]
        db = container.db
        before = _counts(db)
        job = container.task_engine.get_job(task_id)
        payload = job["payload"]

        db.execute("DELETE FROM generation_task WHERE task_id = ?", (task_id,))
        db.execute(
            "UPDATE task_run SET status = 'running', finished_at = NULL, error = NULL WHERE id = ?",
            (task_id,),
        )
        task = container.task_repository.get(task_id)
        result = container.generation_job_service.run_durable_job(task, payload)
        assert result["status"] == "succeeded"
        assert result["memory_write"]["idempotent_replay"] is True
        after = _counts(db)
        for table in ("memory_write_event", "memory_item"):
            assert after[table] == before[table], table
        assert after["generation_task"] == before["generation_task"]
        assert after["prompt_enhancement_run"] > before["prompt_enhancement_run"]


def test_canceled_managed_task_stops_before_provider_call(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        container = app.state.container
        task = container.task_repository.create(
            tenant_id="tenant_demo",
            user_id="user_demo",
            task_type="generation",
            status="canceled",
            input_data={"trace_id": "trace_canceled"},
        )
        request = GenerationTaskRequest(
            raw_prompt=PROMPT,
            user_id="user_demo",
            async_mode=True,
        )
        with pytest.raises(GatewayError) as excinfo:
            container.orchestrator.run_generation(
                request,
                task_id=task["id"],
                trace_id="trace_canceled",
                managed_task=True,
            )
        assert excinfo.value.code == "task_canceled"
        starts = container.db.fetchall(
            "SELECT id FROM audit_log WHERE action = 'provider.call.started' AND resource_id = ?",
            (task["id"],),
        )
        assert starts == []
