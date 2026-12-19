from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app

ROOT = Path(__file__).resolve().parents[2]
PROMPT = "V5-1 契约：雨夜上海街头，红色风衣女孩撑伞，电影感，5秒，16:9"


def _settings(base: Path, **overrides) -> Settings:
    base.mkdir(parents=True, exist_ok=True)
    data = base / "data"
    return Settings(
        base_dir=ROOT,
        data_dir=data,
        db_path=data / "v5_1.sqlite",
        object_dir=data / "objects",
        vector_path=data / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
        **overrides,
    )


def _queued_task(
    container,
    *,
    tenant_id: str = "tenant_demo",
    status: str = "queued",
    options: dict | None = None,
) -> dict:
    return container.task_repository.create(
        tenant_id=tenant_id,
        user_id="user_demo",
        task_type="video_decompose",
        status=status,
        video_id="video_v5",
        input_data={
            "trace_id": "trace_v5_queue",
            "options": options or {"project_id": "project_v5", "canvas_id": "canvas_v5"},
        },
    )


def _actions(container, resource_id: str) -> list[str]:
    return [
        row["action"]
        for row in container.db.fetchall(
            "SELECT action FROM audit_log WHERE resource_id = ? ORDER BY created_at",
            (resource_id,),
        )
    ]


def _wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_generation_idempotency_replays_without_rerunning_pipeline(client):
    container = client.app.state.container
    payload = {"raw_prompt": PROMPT, "project_id": "project_v5", "canvas_id": "canvas_v5"}
    headers = {"Idempotency-Key": "gen-replay-v5"}

    first = client.post("/api/v1/generation/tasks", json=payload, headers=headers)
    assert first.status_code == 200, first.text
    assert first.headers.get("Idempotency-Replayed") is None
    body = first.json()
    assert body["provider_input"]["raw_prompt_passthrough"] is False
    assert "enhanced_prompt" in body and "quality_result" in body and "memory_refs" in body

    tables = ("task_run", "generation_task", "prompt_enhancement_run", "memory_write_event")
    before = {
        table: container.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in tables
    }
    calls: list[int] = []
    original = container.orchestrator.run_generation

    def forbidden(*args, **kwargs):
        calls.append(1)
        raise AssertionError("orchestrator must not run during an idempotent replay")

    container.orchestrator.run_generation = forbidden
    try:
        replay = client.post("/api/v1/generation/tasks", json=payload, headers=headers)
    finally:
        container.orchestrator.run_generation = original
    assert replay.status_code == 200, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json() == body
    assert calls == []
    after = {
        table: container.db.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in tables
    }
    assert after == before

    actions = [
        row["action"]
        for row in container.db.fetchall("SELECT action FROM audit_log WHERE action LIKE 'idempotency.%'")
    ]
    assert "idempotency.replay" in actions
    metrics = client.get("/metrics").json()
    assert any(key.startswith("idempotency.replay") for key in metrics["counters"])

    record = container.db.fetchone("SELECT * FROM idempotency_record")
    assert record["tenant_id"] == "tenant_demo"
    assert record["operation"] == "generation.create"
    assert record["idempotency_key"] == "gen-replay-v5"
    assert record["status"] == "completed"
    assert len(record["request_fingerprint"]) == 64
    assert "raw_prompt" not in record
    snapshot = json.loads(record["response_json"])
    assert "raw_prompt" not in snapshot
    assert snapshot["task_id"] == body["task_id"]
    assert PROMPT not in record["request_fingerprint"]
    audit_dump = json.dumps(
        container.db.fetchall("SELECT detail_json FROM audit_log WHERE action LIKE 'idempotency.%'"),
        ensure_ascii=False,
    )
    assert PROMPT not in audit_dump


def test_generation_idempotency_conflict_invalid_key_and_tenant_scope(client):
    container = client.app.state.container
    payload = {"raw_prompt": PROMPT, "project_id": "project_v5", "canvas_id": "canvas_v5"}
    headers = {"Idempotency-Key": "shared-key-v5"}
    first = client.post("/api/v1/generation/tasks", json=payload, headers=headers)
    assert first.status_code == 200, first.text
    first_body = first.json()
    gen_count = container.db.fetchone("SELECT COUNT(*) AS n FROM generation_task")["n"]

    conflict = client.post(
        "/api/v1/generation/tasks",
        json={**payload, "raw_prompt": PROMPT + " 另一个完全不同的提示词"},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"
    assert "另一个完全不同" not in conflict.text
    assert container.db.fetchone("SELECT COUNT(*) AS n FROM generation_task")["n"] == gen_count
    assert any(a == "idempotency.conflict" for a in [r["action"] for r in container.db.fetchall("SELECT action FROM audit_log")])

    invalid = client.post(
        "/api/v1/generation/tasks",
        json=payload,
        headers={"Idempotency-Key": "bad key!"},
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "validation_error"
    assert invalid.json()["error"]["details"]["field"] == "Idempotency-Key"
    assert "bad key!" not in invalid.text
    assert container.db.fetchone("SELECT COUNT(*) AS n FROM generation_task")["n"] == gen_count

    other_headers = {"Idempotency-Key": "shared-key-v5", "X-Tenant-Id": "tenant_other"}
    other = client.post("/api/v1/generation/tasks", json=payload, headers=other_headers)
    assert other.status_code == 200, other.text
    assert other.headers.get("Idempotency-Replayed") is None
    assert other.json()["task_id"] != first_body["task_id"]
    other_body = other.json()
    other_replay = client.post("/api/v1/generation/tasks", json=payload, headers=other_headers)
    assert other_replay.status_code == 200
    assert other_replay.headers.get("Idempotency-Replayed") == "true"
    assert other_replay.json() == other_body
    rows = container.db.fetchall(
        "SELECT tenant_id, status FROM idempotency_record WHERE idempotency_key = ? ORDER BY tenant_id",
        ("shared-key-v5",),
    )
    assert rows == [
        {"tenant_id": "tenant_demo", "status": "completed"},
        {"tenant_id": "tenant_other", "status": "completed"},
    ]


def test_generation_without_key_keeps_legacy_behavior(client):
    container = client.app.state.container
    ids = []
    for index in range(2):
        response = client.post(
            "/api/v1/generation/tasks",
            json={"raw_prompt": f"{PROMPT} 第{index}次"},
        )
        assert response.status_code == 200, response.text
        assert response.headers.get("Idempotency-Replayed") is None
        ids.append(response.json()["task_id"])
    assert ids[0] != ids[1]
    assert container.db.fetchone("SELECT COUNT(*) AS n FROM idempotency_record")["n"] == 0


def test_idempotency_disabled_switch_ignores_header(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path / "disabled", idempotency_enabled=False))
    with TestClient(app) as client:
        container = client.app.state.container
        payload = {"raw_prompt": PROMPT}
        first = client.post("/api/v1/generation/tasks", json=payload, headers={"Idempotency-Key": "same-key"})
        second = client.post("/api/v1/generation/tasks", json=payload, headers={"Idempotency-Key": "same-key"})
        assert first.status_code == 200 and second.status_code == 200
        assert first.headers.get("Idempotency-Replayed") is None
        assert second.headers.get("Idempotency-Replayed") is None
        assert first.json()["task_id"] != second.json()["task_id"]
        assert container.db.fetchone("SELECT COUNT(*) AS n FROM idempotency_record")["n"] == 0


def test_queue_cancel_queued_task_api_events_canvas_and_replay(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path / "queue",
            task_engine="queue",
            queue_workers=1,
            task_retry_max=0,
            task_timeout_ms=5000,
            canvas_sync_enabled=True,
        )
    )
    with TestClient(app) as client:
        container = app.state.container
        engine = container.task_engine
        engine.stop()
        original_start = engine.start
        engine.start = lambda: None  # keep the submitted decompose job queued until canceled
        try:
            video = client.post("/api/v1/videos", json={"uri": "mock://v5/queue-cancel.mp4", "filename": "queue-cancel.mp4"})
            assert video.status_code == 200, video.text
            video_id = video.json()["video_id"]
            submitted = client.post(
                "/api/v1/decompose-tasks",
                json={
                    "video_id": video_id,
                    "idempotency_key": "v5-queue-cancel",
                    "options": {"project_id": "project_v5", "canvas_id": "canvas_cancel_v5"},
                },
            )
            assert submitted.status_code == 200, submitted.text
            assert submitted.json()["status"] == "queued"
            task_id = submitted.json()["task_id"]

            cancelled = client.post(f"/api/v1/tasks/{task_id}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            body = cancelled.json()
            assert body["task_id"] == task_id
            assert body["task_type"] == "video_decompose"
            assert body["status"] == "canceled"
            assert body["previous_status"] == "queued"
            assert body["canceled"] is True
            assert body["idempotent_replay"] is False
            assert body["finished_at"]
            assert body["execution_mode"] == "queue"
            detail = client.get(f"/api/v1/tasks/{task_id}")
            assert detail.status_code == 200 and detail.json()["status"] == "canceled"

            events = container.db.fetchall(
                "SELECT * FROM event_store WHERE event_type = 'task.canceled' AND task_id = ?",
                (task_id,),
            )
            assert len(events) == 1
            payload = json.loads(events[0]["payload_json"])
            assert payload["status"] == "canceled"
            assert payload["previous_status"] == "queued"
            assert payload["task_type"] == "video_decompose"
            assert payload["video_id"] == video_id
            assert events[0]["tenant_id"] == "tenant_demo"
            assert events[0]["project_id"] == "project_v5"
            assert events[0]["canvas_id"] == "canvas_cancel_v5"
            assert events[0]["trace_id"]

            canvas = client.get("/api/v1/canvas/canvas_cancel_v5/task-status")
            assert canvas.status_code == 200, canvas.text
            items = canvas.json()["items"]
            assert any(item["task_id"] == task_id and item["status"] == "canceled" for item in items)
            node_events = container.db.fetchall(
                "SELECT payload_json FROM event_store WHERE event_type = 'canvas.node.status' AND task_id = ?",
                (task_id,),
            )
            assert any(json.loads(row["payload_json"]).get("node_status") == "canceled" for row in node_events)

            replay = client.post(f"/api/v1/tasks/{task_id}/cancel")
            assert replay.status_code == 200
            assert replay.json()["idempotent_replay"] is True
            assert replay.json()["previous_status"] == "canceled"
            assert replay.json()["status"] == "canceled"
            assert len(container.db.fetchall(
                "SELECT * FROM event_store WHERE event_type = 'task.canceled' AND task_id = ?", (task_id,)
            )) == 1

            other_tenant = client.post(
                f"/api/v1/tasks/{task_id}/cancel", headers={"X-Tenant-Id": "tenant_other"}
            )
            assert other_tenant.status_code == 404
            assert client.get(f"/api/v1/tasks/{task_id}").json()["status"] == "canceled"

            assert "task.canceled" in _actions(container, task_id)
            metrics = client.get("/metrics").json()
            assert any(key.startswith("task.canceled") for key in metrics["counters"])
            assert container.db.fetchone(
                "SELECT COUNT(*) AS n FROM segment WHERE task_id = ?", (task_id,)
            )["n"] == 0
        finally:
            engine.start = original_start


def test_queue_cancel_running_task_via_api_discards_result(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path / "running",
            task_engine="queue",
            queue_workers=1,
            task_retry_max=0,
            task_timeout_ms=5000,
        )
    )
    with TestClient(app) as client:
        container = app.state.container
        task = _queued_task(container)
        engine = container.task_engine
        started = threading.Event()
        release = threading.Event()

        def run():
            started.set()
            release.wait(timeout=5)
            return {"status": "success", "should_not_persist": True}

        engine.submit(task["id"], run)
        assert started.wait(3)
        assert container.task_repository.get(task["id"])["status"] == "running"
        cancelled = client.post(f"/api/v1/tasks/{task['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "canceled"
        assert cancelled.json()["previous_status"] == "running"
        release.set()
        assert _wait_for(lambda: "task.canceled_result_discarded" in _actions(container, task["id"]))
        final = client.get(f"/api/v1/tasks/{task['id']}")
        assert final.status_code == 200
        assert final.json()["status"] == "canceled"
        assert final.json()["output"].get("should_not_persist") is None
        assert final.json()["output"].get("canceled") is True
        assert "task.finished" not in _actions(container, task["id"])


def test_cancel_rejections_for_terminal_unknown_cross_tenant_and_sync_engine(client):
    container = client.app.state.container
    generated = client.post("/api/v1/generation/tasks", json={"raw_prompt": PROMPT})
    assert generated.status_code == 200, generated.text
    task_id = generated.json()["task_id"]
    terminal_status = container.task_repository.get(task_id)["status"]

    terminal = client.post(f"/api/v1/tasks/{task_id}/cancel")
    assert terminal.status_code == 409
    assert terminal.json()["error"]["code"] == "task_not_cancelable"
    assert terminal.json()["error"]["details"]["status"] == terminal_status
    assert client.get(f"/api/v1/tasks/{task_id}").json()["status"] == terminal_status
    assert container.db.fetchall(
        "SELECT * FROM event_store WHERE event_type = 'task.canceled' AND task_id = ?", (task_id,)
    ) == []

    missing = client.post("/api/v1/tasks/task_missing/cancel")
    assert missing.status_code == 404

    running = _queued_task(container, status="running")
    unsupported = client.post(f"/api/v1/tasks/{running['id']}/cancel")
    assert unsupported.status_code == 409
    assert unsupported.json()["error"]["code"] == "task_cancel_unsupported"
    assert unsupported.json()["error"]["details"]["task_engine"] == "synchronous"
    assert container.task_repository.get(running["id"])["status"] == "running"

    cross = client.post(
        f"/api/v1/tasks/{running['id']}/cancel", headers={"X-Tenant-Id": "tenant_other"}
    )
    assert cross.status_code == 404
    assert container.task_repository.get(running["id"])["status"] == "running"
    assert "task.cancel.rejected" in _actions(container, running["id"])


def test_cancel_rbac_roles_and_scoped_api_keys(tmp_path: Path) -> None:
    app = create_app(
        _settings(tmp_path / "rbac", rbac_enabled=True, task_engine="queue", queue_workers=1)
    )
    with TestClient(app) as client:
        container = app.state.container
        queued = _queued_task(container)
        denied = client.post(f"/api/v1/tasks/{queued['id']}/cancel")  # no role => least privilege viewer
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "forbidden"
        assert container.task_repository.get(queued["id"])["status"] == "queued"
        for role in ("viewer", "auditor"):
            response = client.post(
                f"/api/v1/tasks/{queued['id']}/cancel", headers={"X-Role": role}
            )
            assert response.status_code == 403, response.text
        audit_rows = container.db.fetchall(
            "SELECT detail_json FROM audit_log WHERE action = 'rbac.denied'"
        )
        assert audit_rows and any("'task:cancel'" in row["detail_json"] or 'task:cancel' in row["detail_json"] for row in audit_rows)

        editor_task = _queued_task(container)
        editor = client.post(
            f"/api/v1/tasks/{editor_task['id']}/cancel", headers={"X-Role": "editor"}
        )
        assert editor.status_code == 200, editor.text
        assert editor.json()["status"] == "canceled"
        admin_task = _queued_task(container)
        admin = client.post(
            f"/api/v1/tasks/{admin_task['id']}/cancel", headers={"X-Role": "admin"}
        )
        assert admin.status_code == 200, admin.text

    app_keys = create_app(
        _settings(
            tmp_path / "rbac_keys",
            rbac_enabled=True,
            api_key_auth_enabled=True,
            task_engine="queue",
            queue_workers=1,
        )
    )
    with TestClient(app_keys) as client:
        container = app_keys.state.container
        no_key = client.post("/api/v1/tasks/task_missing/cancel")
        assert no_key.status_code == 401
        limited = container.api_key_service.create(
            tenant_id="tenant_demo", user_id="user_demo", role="editor", name="limited",
            scopes=["generation:submit"],
        )
        limited_headers = {"X-API-Key": limited["api_key"]}
        denied_task = _queued_task(container)
        limited_response = client.post(
            f"/api/v1/tasks/{denied_task['id']}/cancel", headers=limited_headers
        )
        assert limited_response.status_code == 403, limited_response.text
        assert container.task_repository.get(denied_task["id"])["status"] == "queued"

        allowed = container.api_key_service.create(
            tenant_id="tenant_demo", user_id="user_demo", role="editor", name="cancel-enabled",
            scopes=["task:cancel"],
        )
        allowed_task = _queued_task(container)
        allowed_response = client.post(
            f"/api/v1/tasks/{allowed_task['id']}/cancel",
            headers={"X-API-Key": allowed["api_key"]},
        )
        assert allowed_response.status_code == 200, allowed_response.text
        assert allowed_response.json()["status"] == "canceled"
        audits = json.dumps(container.db.fetchall("SELECT detail_json FROM audit_log"), ensure_ascii=False)
        assert limited["api_key"] not in audits
        assert allowed["api_key"] not in audits


def test_cancel_with_event_bus_disabled_persists_without_fabricated_event(tmp_path: Path) -> None:
    app = create_app(
        _settings(
            tmp_path / "events_off",
            task_engine="queue",
            queue_workers=1,
            event_bus_enabled=False,
        )
    )
    with TestClient(app) as client:
        container = app.state.container
        engine = container.task_engine
        engine.stop()
        original_start = engine.start
        engine.start = lambda: None
        try:
            task = _queued_task(container)
            response = client.post(f"/api/v1/tasks/{task['id']}/cancel")
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "canceled"
            assert container.task_repository.get(task["id"])["status"] == "canceled"
            assert container.db.fetchall(
                "SELECT * FROM event_store WHERE event_type = 'task.canceled'"
            ) == []
            assert client.get(f"/api/v1/tasks/{task['id']}").json()["status"] == "canceled"
        finally:
            engine.start = original_start

