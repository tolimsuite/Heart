from __future__ import annotations

import time
from pathlib import Path

from app.capabilities.governance.scheduler import SchedulerService, SchedulerWorker
from app.infrastructure.persistence.database import Database


def _scheduler(tmp_path: Path) -> tuple[SchedulerService, Database]:
    db = Database(tmp_path / "scheduler.sqlite")
    db.init_schema()
    return SchedulerService(db, tick_seconds=0.05), db


def test_scheduler_interval_job_runs_and_reschedules(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    job = scheduler.register_job(
        name="memory.reconcile", job_type="memory.reconcile", interval_seconds=60,
        payload={"tenant_id": "tenant_demo"}, run_at="2000-01-01T00:00:00+00:00",
    )
    calls: list[dict] = []
    result = scheduler.run_due({"memory.reconcile": lambda item: calls.append(item["payload"])})
    assert result == {"claimed": 1, "succeeded": 1, "retried": 0, "failed": 0}
    assert calls == [{"tenant_id": "tenant_demo"}]
    updated = scheduler.get_job(job["id"])
    assert updated is not None and updated["enabled"] is True
    assert updated["last_status"] == "success"
    assert updated["next_run_at"] > "2026-01-01"
    assert scheduler.run_due({"memory.reconcile": lambda item: calls.append(item["payload"])})["claimed"] == 0


def test_scheduler_one_shot_job_disables_after_success(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    job = scheduler.register_job(
        name="one-shot", job_type="noop", interval_seconds=0,
        run_at="2000-01-01T00:00:00+00:00",
    )
    result = scheduler.run_due({"noop": lambda item: None})
    assert result["succeeded"] == 1
    updated = scheduler.get_job(job["id"])
    assert updated is not None and updated["enabled"] is False
    assert updated["last_status"] == "success"


def test_scheduler_retries_then_disables_after_max_attempts(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    job = scheduler.register_job(
        name="flaky", job_type="flaky", interval_seconds=60, max_attempts=2,
        run_at="2000-01-01T00:00:00+00:00",
    )
    calls: list[int] = []

    def fail(item: dict) -> None:
        calls.append(1)
        raise RuntimeError("boom")

    first = scheduler.run_due({"flaky": fail}, backoff_seconds=600)
    assert first["retried"] == 1
    current = scheduler.get_job(job["id"])
    assert current["last_status"] == "retry" and current["enabled"] is True
    scheduler.db.execute(
        "UPDATE scheduled_job SET next_run_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", job["id"]),
    )
    second = scheduler.run_due({"flaky": fail}, backoff_seconds=600)
    assert second["failed"] == 1
    current = scheduler.get_job(job["id"])
    assert current["last_status"] == "failed" and current["enabled"] is False
    assert len(calls) == 2


def test_scheduler_lease_expiry_allows_another_worker_to_claim(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    scheduler.register_job(
        name="leased", job_type="noop", interval_seconds=60,
        run_at="2000-01-01T00:00:00+00:00",
    )
    claimed = scheduler.claim_due(lease_seconds=60)
    assert len(claimed) == 1
    assert scheduler.claim_due(lease_seconds=60) == []
    scheduler.db.execute(
        "UPDATE scheduled_job SET lease_expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", claimed[0]["id"]),
    )
    reclaimed = scheduler.claim_due(lease_seconds=60)
    assert len(reclaimed) == 1 and reclaimed[0]["attempts"] == 2


def test_scheduler_worker_runs_background_jobs(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    job = scheduler.register_job(
        name="background", job_type="background", interval_seconds=60,
        run_at="2000-01-01T00:00:00+00:00",
    )
    seen: list[str] = []
    worker = SchedulerWorker(
        scheduler, {"background": lambda item: seen.append(item["name"])},
        poll_interval_seconds=0.05,
    )
    worker.start()
    deadline = time.monotonic() + 2
    try:
        while time.monotonic() < deadline and not seen:
            time.sleep(0.01)
    finally:
        worker.stop()
    assert seen == ["background"]
    assert scheduler.get_job(job["id"])["last_status"] == "success"

def test_scheduler_worker_runs_registered_public_job(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from app.core.config.settings import Settings
    from app.core.main import create_app

    base = tmp_path / "data"
    settings = Settings(
        base_dir=Path(__file__).resolve().parents[2],
        data_dir=base,
        db_path=base / "api.sqlite",
        object_dir=base / "objects",
        vector_path=base / "vectors.json",
        harness_dir=Path(__file__).resolve().parents[2] / "configs" / "harness",
        scheduler_enabled=True,
        scheduler_tick_seconds=0.05,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/maintenance/jobs",
            json={
                "name": "reconcile-demo",
                "job_type": "memory.vector_reconcile",
                "interval_seconds": 60,
                "run_at": "2000-01-01T00:00:00+00:00",
            },
        )
        assert response.status_code == 200, response.text
        job_id = response.json()["id"]
        import time
        deadline = time.monotonic() + 2
        job = {}
        while time.monotonic() < deadline:
            jobs = client.get("/api/v1/maintenance/jobs").json()["items"]
            job = next((item for item in jobs if item["id"] == job_id), {})
            if job.get("last_status") == "success":
                break
            time.sleep(0.02)
        assert job.get("last_status") == "success", job
        assert job.get("payload", {}).get("tenant_id") == "tenant_demo"

def test_generation_polling_reconcile_job_uses_configured_interval(tmp_path: Path) -> None:
    from app.core.config.settings import Settings
    from app.core.main import create_app

    root = Path(__file__).resolve().parents[2]

    def _settings(tag: str, **overrides) -> Settings:
        base = tmp_path / tag
        values = dict(
            base_dir=root,
            data_dir=base,
            db_path=base / "scheduler.sqlite",
            object_dir=base / "objects",
            vector_path=base / "vectors.json",
            harness_dir=root / "configs" / "harness",
            scheduler_enabled=True,
        )
        values.update(overrides)
        return Settings(**values)

    default_jobs = create_app(_settings("default")).state.container.scheduler_service.list_jobs()
    default_by_name = {job["name"]: job for job in default_jobs}
    reconcile = default_by_name["generation-polling-reconcile"]
    assert reconcile["job_type"] == "generation.polling.reconcile"
    assert reconcile["interval_seconds"] == 30
    assert reconcile["payload"] == {"limit": 20}
    assert default_by_name["webhook-pending-delivery"]["interval_seconds"] == 30
    assert default_by_name["alert-notifications"]["interval_seconds"] == 30
    assert default_by_name["outbox-dispatch"]["interval_seconds"] == 10

    custom_jobs = create_app(
        _settings("custom", generation_polling_reconcile_interval_seconds=45)
    ).state.container.scheduler_service.list_jobs()
    custom_by_name = {job["name"]: job for job in custom_jobs}
    assert custom_by_name["generation-polling-reconcile"]["interval_seconds"] == 45
    assert custom_by_name["generation-polling-reconcile"]["job_type"] == "generation.polling.reconcile"
    assert custom_by_name["generation-polling-reconcile"]["payload"] == {"limit": 20}
    assert {
        name: job["interval_seconds"]
        for name, job in custom_by_name.items()
        if name != "generation-polling-reconcile"
    } == {
        name: job["interval_seconds"]
        for name, job in default_by_name.items()
        if name != "generation-polling-reconcile"
    }


def test_scheduler_metrics_summary_exposes_due_leased_and_failed(tmp_path: Path) -> None:
    scheduler, _ = _scheduler(tmp_path)
    scheduler.register_job(
        name="metrics-due", job_type="noop", interval_seconds=60,
        run_at="2000-01-01T00:00:00+00:00",
    )
    summary = scheduler.metrics_summary()
    assert summary["total"] == 1 and summary["enabled"] == 1 and summary["due"] == 1
    claimed = scheduler.claim_due(lease_seconds=60)
    assert scheduler.metrics_summary()["leased"] == 1
    scheduler.fail(str(claimed[0]["id"]), str(claimed[0]["lease_owner"]), "boom", retryable=False)
    summary = scheduler.metrics_summary()
    assert summary["failed"] == 1
    assert summary["by_job_type"] == [{"job_type": "noop", "count": 1, "failed": 1}]
