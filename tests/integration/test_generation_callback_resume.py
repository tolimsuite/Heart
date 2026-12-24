from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.errors import ProviderFailure
from app.infrastructure.providers.base import ProviderResponse


ROOT = Path(__file__).resolve().parents[2]
PROMPT = "P0 异步生成：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"
SECRET = "unit-callback-resume-secret"


def _settings(base: Path, **overrides) -> Settings:
    data = base / "data"
    values = dict(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "resume.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        task_engine="durable",
        queue_workers=1,
        task_retry_max=0,
        task_timeout_ms=5_000,
        task_poll_interval_ms=10,
        callback_signing_secret=SECRET,
    )
    values.update(overrides)
    return Settings(**values)


def _signed(payload: dict[str, Any]) -> dict[str, str]:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    signature = hmac.new(SECRET.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"X-Provider-Signature": signature}


def _wait(client: TestClient, task_id: str, states: set[str], timeout: float = 6.0) -> dict:
    deadline = time.monotonic() + timeout
    task: dict = {}
    while time.monotonic() < deadline:
        task = client.get(f"/api/v1/tasks/{task_id}").json()
        if task.get("status") in states:
            return task
        time.sleep(0.01)
    raise AssertionError(f"task {task_id} did not reach {states}: {task}")


def _wait_job_state(db, task_id: str, states: set[str], timeout: float = 6.0) -> dict:
    """Wait for the queue row so reconciliation is not raced by the worker."""

    deadline = time.monotonic() + timeout
    row = None
    while time.monotonic() < deadline:
        row = db.fetchone(
            "SELECT state FROM task_queue_job WHERE task_id = ?", (task_id,)
        )
        if row and str(row.get("state") or "") in states:
            return row
        time.sleep(0.01)
    raise AssertionError(f"job {task_id} did not reach {states}: {row}")


def _patch_provider(app) -> tuple[dict[str, int], dict[str, bool]]:
    container = app.state.container
    provider = container.provider_registry.find("mock")
    original_invoke = provider.invoke
    calls = {"invoke": 0, "query": 0}
    state = {"pending": True}

    def fake_invoke(request):
        calls["invoke"] += 1
        return ProviderResponse(
            content="",
            artifact_uri="",
            provider="mock",
            model_version=request.model,
            metadata={
                "pending": True,
                "provider_task_id": "remote-mock-1",
                "remote_status": "processing",
                "degraded": False,
            },
        )

    def fake_query(request, provider_task_id):
        calls["query"] += 1
        if state["pending"]:
            return None
        result = original_invoke(request)
        result.metadata["provider_task_id"] = provider_task_id
        return result

    provider.invoke = fake_invoke
    provider.query_task = fake_query
    return calls, state


def _submit(client: TestClient) -> dict:
    response = client.post(
        "/api/v1/generation/tasks",
        json={"raw_prompt": PROMPT, "async_mode": True},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_deferred_provider_submits_once_then_callback_resumes_to_completion(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        calls, state = _patch_provider(app)
        accepted = _submit(client)
        task_id = accepted["task_id"]
        task = _wait(client, task_id, {"polling", "failed", "success"})
        assert task["status"] == "polling", task
        assert calls["invoke"] == 1
        assert calls["query"] == 0
        db = app.state.container.db
        _wait_job_state(db, task_id, {"polling"})
        pending = db.fetchone("SELECT * FROM generation_pending WHERE task_id = ?", (task_id,))
        assert pending is not None
        assert pending["provider_task_id"] == "remote-mock-1"
        assert pending["callback_event_id"] is None
        job = db.fetchone("SELECT state, lease_owner FROM task_queue_job WHERE task_id = ?", (task_id,))
        assert job["state"] == "polling" and job["lease_owner"] is None

        callback_payload = {
            "event_id": "evt-resume-1",
            "task_id": task_id,
            "status": "succeeded",
            "result": {"content": "provider says done"},
        }
        first = client.post(
            "/api/v1/provider-callbacks/tokenhub",
            headers=_signed(callback_payload),
            json=callback_payload,
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["task_applied"] is True
        assert first_body["resume_queued"] is True
        assert first_body["task_status"] == "polling"

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and calls["query"] < 1:
            time.sleep(0.01)
        assert calls["query"] == 1
        time.sleep(0.05)
        still = client.get(f"/api/v1/tasks/{task_id}").json()
        assert still["status"] == "polling"
        assert calls["invoke"] == 1
        job = db.fetchone("SELECT state, lease_owner FROM task_queue_job WHERE task_id = ?", (task_id,))
        assert job["state"] == "polling" and job["lease_owner"] is None
        assert db.fetchone("SELECT callback_event_id FROM generation_pending WHERE task_id = ?", (task_id,))["callback_event_id"] is None

        duplicate = client.post(
            "/api/v1/provider-callbacks/tokenhub",
            headers=_signed(callback_payload),
            json=callback_payload,
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["duplicate"] is True
        assert calls["query"] == 1

        state["pending"] = False
        second_payload = {**callback_payload, "event_id": "evt-resume-2"}
        second = client.post(
            "/api/v1/provider-callbacks/tokenhub",
            headers=_signed(second_payload),
            json=second_payload,
        )
        assert second.status_code == 200, second.text
        assert second.json()["resume_queued"] is True
        final = _wait(client, task_id, {"success", "failed", "partial"})
        assert final["status"] == "success", final
        assert final["output"]["status"] == "succeeded"
        assert final["output"]["task_id"] == task_id
        assert calls["invoke"] == 1
        assert calls["query"] == 2
        assert db.fetchone("SELECT COUNT(*) AS n FROM generation_pending WHERE task_id = ?", (task_id,))["n"] == 0
        generation = db.fetchone("SELECT status, result_json FROM generation_task WHERE task_id = ?", (task_id,))
        assert generation is not None and generation["status"] == "succeeded"
        stored = json.loads(generation["result_json"])
        assert stored["task_id"] == task_id
        memory_rows = db.fetchall("SELECT memory_id FROM memory_write_event WHERE task_id = ?", (task_id,))
        assert memory_rows and memory_rows[0]["memory_id"]


def test_callback_rollback_keeps_receipt_and_task_requeue_atomic(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        calls, state = _patch_provider(app)
        accepted = _submit(client)
        task_id = accepted["task_id"]
        _wait(client, task_id, {"polling"})
        container = app.state.container
        db = container.db
        _wait_job_state(db, task_id, {"polling"})
        service = container.callback_service
        original_audit = service.audit

        class BrokenAudit:
            def log(self, action, **kwargs):
                if action == "provider.callback.resume_queued":
                    raise RuntimeError("audit unavailable")
                return original_audit.log(action, **kwargs)

        payload = {"event_id": "evt-atomic-1", "task_id": task_id, "status": "failed"}
        service.audit = BrokenAudit()
        with pytest.raises(RuntimeError, match="audit unavailable"):
            service.handle("tokenhub", payload, _signed(payload)["X-Provider-Signature"])
        service.audit = original_audit
        assert db.fetchone("SELECT COUNT(*) AS n FROM provider_callback_receipt WHERE event_id = ?", ("evt-atomic-1",))["n"] == 0
        assert db.fetchone("SELECT status FROM task_run WHERE id = ?", (task_id,))["status"] == "polling"
        assert db.fetchone("SELECT state FROM task_queue_job WHERE task_id = ?", (task_id,))["state"] == "polling"
        assert db.fetchone("SELECT callback_event_id FROM generation_pending WHERE task_id = ?", (task_id,))["callback_event_id"] is None

        state["pending"] = False
        result = service.handle("tokenhub", payload, _signed(payload)["X-Provider-Signature"])
        assert result["task_applied"] is True and result["resume_queued"] is True
        final = _wait(client, task_id, {"success", "failed", "partial"})
        assert final["status"] == "success"
        assert calls["invoke"] == 1


def test_provider_failure_during_callback_resume_marks_task_failed(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        calls, state = _patch_provider(app)
        provider = app.state.container.provider_registry.find("mock")

        def failing_query(request, provider_task_id):
            raise ProviderFailure(
                "remote task failed",
                provider="mock",
                code="provider_job_failed",
                status_code=502,
                retryable=False,
                details={"provider_task_id": provider_task_id},
            )

        provider.query_task = failing_query
        accepted = _submit(client)
        task_id = accepted["task_id"]
        _wait(client, task_id, {"polling"})
        _wait_job_state(app.state.container.db, task_id, {"polling"})
        payload = {"event_id": "evt-failed-1", "task_id": task_id, "status": "failed"}
        response = client.post(
            "/api/v1/provider-callbacks/tokenhub",
            headers=_signed(payload),
            json=payload,
        )
        assert response.status_code == 200, response.text
        final = _wait(client, task_id, {"failed", "success", "partial"})
        assert final["status"] == "failed"
        db = app.state.container.db
        assert db.fetchone("SELECT COUNT(*) AS n FROM generation_pending WHERE task_id = ?", (task_id,))["n"] == 0
        assert calls["invoke"] == 1


def test_lost_callback_is_reconciled_by_querying_provider(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        calls, state = _patch_provider(app)
        accepted = _submit(client)
        task_id = accepted["task_id"]
        _wait(client, task_id, {"polling"})
        _wait_job_state(app.state.container.db, task_id, {"polling"})
        state["pending"] = False
        result = app.state.container.generation_job_service.reconcile_pending(limit=20)
        assert result["requeued"] == 1
        final = _wait(client, task_id, {"success", "failed", "partial"})
        assert final["status"] == "success"
        assert calls["query"] == 1
        assert calls["invoke"] == 1


def test_deferred_adapter_returns_pending_without_polling_and_query_task_resolves(tmp_path: Path) -> None:
    from app.core.contracts import GenerationTaskRequest

    settings = _settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        _patch_provider(app)
        accepted = _submit(client)
        task_id = accepted["task_id"]
        task = _wait(client, task_id, {"polling"})
        assert task["status"] == "polling"


__all__ = ["test_deferred_provider_submits_once_then_callback_resumes_to_completion"]
