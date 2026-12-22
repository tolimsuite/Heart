from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.core.contracts import ScheduledJobRequest
from app.domain.errors import GatewayError, NotFoundError
from app.domain.ids import iso_now

router = APIRouter(tags=["maintenance"])


@router.get("/maintenance/jobs")
def list_maintenance_jobs(
    enabled: bool | None = None,
    container=Depends(get_container),
):
    items = container.scheduler_service.list_jobs(enabled=enabled)
    return {"count": len(items), "items": items}


@router.post("/maintenance/jobs")
def register_maintenance_job(
    payload: ScheduledJobRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    job = container.scheduler_service.register_job(
        name=payload.name,
        job_type=payload.job_type,
        interval_seconds=payload.interval_seconds,
        payload={**payload.payload, "tenant_id": payload.payload.get("tenant_id") or identity.tenant_id},
        run_at=payload.run_at,
        enabled=payload.enabled,
        max_attempts=payload.max_attempts,
    )
    return job


@router.post("/maintenance/jobs/{job_id}/enable")
def enable_maintenance_job(
    job_id: str,
    container=Depends(get_container),
):
    job = container.scheduler_service.set_enabled(job_id, True)
    if job is None:
        raise NotFoundError("scheduled job not found", details={"job_id": job_id})
    return job


@router.post("/maintenance/jobs/{job_id}/disable")
def disable_maintenance_job(
    job_id: str,
    container=Depends(get_container),
):
    job = container.scheduler_service.set_enabled(job_id, False)
    if job is None:
        raise NotFoundError("scheduled job not found", details={"job_id": job_id})
    return job


@router.post("/maintenance/ticks/run")
def run_maintenance_tick(
    container=Depends(get_container),
):
    return container.scheduler_worker.run_once()

@router.get("/maintenance/task-queue")
def inspect_task_queue(
    state: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    db = container.db
    counts = {
        str(row.get("state")): int(row.get("n") or 0)
        for row in db.fetchall(
            "SELECT state, COUNT(*) AS n FROM task_queue_job GROUP BY state ORDER BY state"
        )
    }
    sql = "SELECT * FROM task_queue_job"
    params: list[Any] = []
    if state:
        sql += " WHERE state = ?"
        params.append(state)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit or 100), 500)))
    rows = db.fetchall(sql, params)
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.pop("payload_json", None) or "{}")
        except Exception:
            item["payload"] = {}
        items.append(item)
    return {"counts": counts, "count": len(items), "items": items}


def _requeue_task(container: Any, task_id: str, *, requested_by: str) -> dict[str, Any]:
    db = container.db
    job = db.fetchone("SELECT * FROM task_queue_job WHERE task_id = ?", (task_id,))
    if job is None:
        raise NotFoundError("task queue job not found", details={"task_id": task_id})
    state = str(job.get("state") or "")
    if state not in {"failed", "canceled"}:
        raise GatewayError(
            "task queue job is not requeueable",
            code="task_not_requeueable",
            status_code=409,
            details={"task_id": task_id, "state": state},
        )
    task = db.fetchone("SELECT * FROM task_run WHERE id = ?", (task_id,))
    if task is None:
        raise NotFoundError("task not found", details={"task_id": task_id})
    now = iso_now()
    with db.transaction():
        db.execute(
            "UPDATE task_queue_job SET state = 'queued', attempts = 0, available_at = ?, "
            "lease_owner = NULL, lease_expires_at = NULL, last_error = NULL, updated_at = ? "
            "WHERE task_id = ?",
            (now, now, task_id),
        )
        db.execute(
            "UPDATE task_run SET status = 'queued', finished_at = NULL, error = NULL, "
            "output_json = '{}' WHERE id = ?",
            (task_id,),
        )
    if container.audit is not None:
        container.audit.log(
            "task.queue.requeued",
            tenant_id=str(task.get("tenant_id") or "unknown"),
            user_id=requested_by,
            trace_id=str(task.get("trace_id") or task_id),
            resource_type="task",
            resource_id=task_id,
            detail={"previous_state": state},
        )
    return {"task_id": task_id, "job_state": "queued", "task_status": "queued"}


@router.post("/maintenance/task-queue/{task_id}/requeue")
def requeue_task_job(
    task_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return _requeue_task(container, task_id, requested_by=identity.user_id)


@router.post("/maintenance/task-queue/replay-failed")
def replay_failed_task_jobs(
    request: Request,
    limit: int = 20,
    container=Depends(get_container),
):
    identity = get_identity(request)
    rows = container.db.fetchall(
        "SELECT task_id FROM task_queue_job WHERE state IN ('failed', 'canceled') "
        "ORDER BY updated_at LIMIT ?",
        (max(1, min(int(limit or 20), 200)),),
    )
    requeued: list[str] = []
    skipped: list[str] = []
    for row in rows:
        task_id = str(row["task_id"])
        try:
            _requeue_task(container, task_id, requested_by=identity.user_id)
            requeued.append(task_id)
        except Exception:
            skipped.append(task_id)
    return {"requeued": requeued, "skipped": skipped, "count": len(requeued)}
