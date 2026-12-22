from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event
from app.capabilities.governance.security.access import has_cross_user_access

router = APIRouter(tags=["tasks"])


@router.get("/tasks/{task_id}")
def get_task(task_id: str, request: Request, container=Depends(get_container)):
    identity = get_identity(request)
    return container.task_query_service.get_task(
        task_id,
        tenant_id=identity.tenant_id,
        requester_user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )


@router.get("/tasks/{task_id}/audit")
def get_task_audit(
    task_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    return container.task_query_service.get_audit(
        task_id,
        tenant_id=identity.tenant_id,
        requester_user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )


def _task_context(task) -> tuple[str | None, str | None]:
    input_data = task.get("input_json")
    input_data = input_data if isinstance(input_data, dict) else {}
    options = input_data.get("options")
    options = options if isinstance(options, dict) else {}
    project_id = options.get("project_id") or input_data.get("project_id")
    canvas_id = options.get("canvas_id") or input_data.get("canvas_id")
    return project_id, canvas_id


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, request: Request, container=Depends(get_container)):
    """Cancel a task. Only queue-engine tasks can be canceled (best effort).

    The persisted state is authoritative: repeating a successful cancel is
    idempotent and never publishes a second task.canceled event. Terminal tasks
    return 409 task_not_cancelable; a non-terminal task on the synchronous engine
    returns 409 task_cancel_unsupported.
    """

    identity = get_identity(request)
    outcome = container.task_lifecycle_service.request_cancel(
        task_id,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )
    task = outcome["task"]
    previous_status = outcome["previous_status"]
    if outcome["changed"]:
        project_id, canvas_id = _task_context(task)
        publish_event(
            container,
            "task.canceled",
            tenant_id=identity.tenant_id,
            user_id=task.get("user_id") or identity.user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            task_id=str(task.get("id") or task_id),
            trace_id=task.get("trace_id"),
            payload={
                "task_type": task.get("task_type"),
                "status": "canceled",
                "previous_status": previous_status,
                "video_id": task.get("video_id"),
                "execution_mode": getattr(container.task_engine, "mode", "unknown"),
            },
            source="task-cancel",
            idempotency_key=f"task.canceled:{task.get('id') or task_id}",
        )
        try:
            container.metrics.incr(
                "task.canceled", task_type=str(task.get("task_type") or "unknown")
            )
        except Exception:
            pass
    return {
        "task_id": str(task.get("id") or task_id),
        "task_type": task.get("task_type"),
        "status": task.get("status"),
        "previous_status": previous_status,
        "canceled": bool(outcome["canceled"]),
        "idempotent_replay": bool(outcome["replayed"]),
        "finished_at": task.get("finished_at"),
        "execution_mode": getattr(container.task_engine, "mode", "unknown"),
    }
