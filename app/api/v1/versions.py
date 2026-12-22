"""V3-3 optional decomposition version-tree / diff endpoints (additive)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event
from app.capabilities.governance.security.access import has_cross_user_access
from app.domain.errors import ValidationError

router = APIRouter(tags=["versions"])


@router.get("/videos/{video_id}/version-tree")
def video_version_tree(
    video_id: str,
    request: Request,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.video_version_service.version_tree(
        video_id=video_id,
        tenant_id=identity.tenant_id,
        requester_user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )


@router.get("/tasks/{task_id}/version-tree")
def task_version_tree(
    task_id: str,
    request: Request,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.video_version_service.version_tree(
        task_id=task_id,
        tenant_id=identity.tenant_id,
        requester_user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )


@router.get("/tasks/{task_id}/diff")
def task_diff(
    task_id: str,
    request: Request,
    against_task_id: str | None = None,
    other_task_id: str | None = None,
    target_task_id: str | None = None,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    other = against_task_id or other_task_id or target_task_id
    if not other:
        raise ValidationError(
            "against_task_id is required",
            details={"required": ["against_task_id"]},
        )
    identity = get_identity(request)
    result = container.video_version_service.diff(
        task_id,
        other,
        tenant_id=identity.tenant_id,
        requester_user_id=identity.user_id,
        privileged=has_cross_user_access(identity),
    )
    publish_event(
        container,
        "video.version_diff.completed",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        task_id=task_id,
        payload={
            "task_id": task_id,
            "other_task_id": other,
            "changed_fields": list(result.get("changed_fields") or []),
            "equal": result.get("equal"),
        },
        source="versioning",
    )
    return result
