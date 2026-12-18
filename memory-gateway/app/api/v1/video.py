from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event
from app.application.contracts import DecomposeTaskRequest, VideoCreateRequest

router = APIRouter(tags=["video"])


def _publish_decompose_events(container, request, payload, result) -> None:
    identity = get_identity(request)
    task_id = result.get("task_id")
    status = str(result.get("status") or "")
    project_id = payload.options.get("project_id")
    canvas_id = payload.options.get("canvas_id")
    base = {
        "task_type": "video_decompose",
        "status": status,
        "video_id": payload.video_id,
        "trigger_type": payload.trigger_type,
        "pipeline_version": payload.pipeline_version,
        "project_id": project_id,
        "canvas_id": canvas_id,
    }
    common = dict(
        tenant_id=identity.tenant_id,
        user_id=payload.user_id,
        project_id=project_id,
        canvas_id=canvas_id,
        task_id=task_id,
        payload=base,
    )
    publish_event(container, "task.created", source="video", **common)
    if status == "queued":
        publish_event(container, "task.queued", source="video", **common)
        return
    publish_event(container, "task.running", source="video", **common)
    outcome = {
        "succeeded": "task.succeeded",
        "partial": "task.partial",
        "timeout": "task.timeout",
    }.get(status, "task.failed")
    publish_event(container, outcome, source="video", **common)
    if status in {"succeeded", "partial"}:
        payload_completed = dict(base)
        counts = result.get("counts") or {}
        payload_completed["counts"] = {
            key: counts.get(key)
            for key in ("segments", "artifacts", "memory_written", "semantic_duplicates")
            if key in counts
        }
        publish_event(
            container,
            "video.decompose.completed",
            tenant_id=identity.tenant_id,
            user_id=payload.user_id,
            project_id=project_id,
            canvas_id=canvas_id,
            task_id=task_id,
            payload=payload_completed,
            source="video",
        )


@router.post("/videos")
def create_video(payload: VideoCreateRequest, container=Depends(get_container)):
    return container.video_service.create_video(payload)


@router.post("/decompose-tasks")
def create_decompose_task(
    payload: DecomposeTaskRequest,
    request: Request,
    container=Depends(get_container),
):
    result = container.video_service.submit_decompose(payload)
    identity = get_identity(request)
    try:
        container.watermark_service.apply_to_response(
            tenant_id=identity.tenant_id,
            task_id=str(result.get("task_id") or ""),
            response=result,
            provider="video-pipeline",
            model=payload.pipeline_version,
            harness_version=None,
            memory_refs=[],
        )
    except Exception:
        pass
    _publish_decompose_events(container, request, payload, result)
    return result


@router.get("/videos/{video_id}/segments")
def get_video_segments(
    video_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    return container.video_service.list_video_segments(
        video_id, tenant_id=identity.tenant_id
    )
