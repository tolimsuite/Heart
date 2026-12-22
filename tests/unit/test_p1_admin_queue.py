from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config.settings import Settings
from app.core.main import create_app
from app.domain.ids import iso_now


ROOT = Path(__file__).resolve().parents[2]


def _app(tmp_path: Path):
    data = tmp_path / "data"
    return create_app(
        Settings(
            base_dir=ROOT,
            data_dir=data,
            db_path=data / "queue.sqlite",
            object_dir=data / "objects",
            vector_path=data / "vectors.json",
            harness_dir=ROOT / "configs" / "harness",
        )
    )


def test_admin_can_inspect_and_requeue_failed_task_jobs(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        container = app.state.container
        task = container.task_repository.create(
            tenant_id="tenant_demo", user_id="user_demo", task_type="generation",
            status="failed", input_data={"trace_id": "trace_requeue"},
        )
        now = iso_now()
        container.db.execute(
            "INSERT INTO task_queue_job (task_id, job_type, payload_json, state, attempts, "
            "max_attempts, available_at, created_at, updated_at) "
            "VALUES (?, 'generation', '{}', 'failed', 1, 3, ?, ?, ?)",
            (task["id"], now, now, now),
        )
        listing = client.get("/api/v1/maintenance/task-queue", params={"state": "failed"})
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["count"] == 1
        assert body["counts"]["failed"] == 1
        assert body["items"][0]["task_id"] == task["id"]

        requeued = client.post(f"/api/v1/maintenance/task-queue/{task['id']}/requeue")
        assert requeued.status_code == 200, requeued.text
        assert requeued.json()["job_state"] == "queued"
        job = container.db.fetchone("SELECT * FROM task_queue_job WHERE task_id = ?", (task["id"],))
        assert job["state"] == "queued" and job["attempts"] == 0 and job["last_error"] is None
        assert container.task_repository.get(task["id"])["status"] == "queued"
        audits = container.db.fetchall(
            "SELECT action FROM audit_log WHERE action = 'task.queue.requeued'"
        )
        assert audits
        denied = client.post(f"/api/v1/maintenance/task-queue/{task['id']}/requeue")
        assert denied.status_code == 409
        assert denied.json()["error"]["code"] == "task_not_requeueable"
