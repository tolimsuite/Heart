"""V4-3 compliance APIs: deletion, retention, provenance, virus scan, stream moderation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.core.contracts import (
    DeletionRequestCreate,
    RetentionRunRequest,
    StreamScanRequest,
    VirusScanRequest,
)
from app.domain.errors import GatewayError

router = APIRouter(tags=["compliance"])


@router.post("/compliance/deletion-requests")
def create_deletion_request(
    payload: DeletionRequestCreate,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    scope = {
        key: getattr(payload, key)
        for key in ("memory_id", "video_id", "task_id", "user_id", "project_id")
        if getattr(payload, key)
    }
    return container.compliance_service.create_deletion_request(
        tenant_id=identity.tenant_id,
        requested_by=identity.user_id,
        scope=scope,
        mode=payload.mode,
        reason=payload.reason,
    )


@router.get("/compliance/deletion-requests/{request_id}")
def get_deletion_request(
    request_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.compliance_service.get_request(
        request_id, tenant_id=identity.tenant_id
    )




@router.post("/compliance/deletion-requests/{request_id}/retry")
def retry_deletion_request(
    request_id: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.compliance_service.retry_deletion_request(
        request_id, tenant_id=identity.tenant_id, requested_by=identity.user_id
    )


@router.post("/compliance/retention/run")
def run_data_retention(
    payload: RetentionRunRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    return container.compliance_service.run_retention(
        tenant_id=identity.tenant_id,
        days=payload.days,
        dry_run=payload.dry_run,
        requested_by=identity.user_id,
    )


@router.get("/compliance/provenance")
def query_aigc_provenance(
    request: Request,
    task_id: str | None = None,
    artifact_id: str | None = None,
    content_hash: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.watermark_service.query(
        identity.tenant_id,
        task_id=task_id,
        artifact_id=artifact_id,
        content_hash=content_hash,
        limit=limit,
    )


@router.post("/compliance/virus-scan")
def virus_scan(
    payload: VirusScanRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    result = container.virus_scan_service.scan(
        payload.content,
        filename=payload.filename,
        tenant_id=identity.tenant_id,
    )
    return {**result, "tenant_id": identity.tenant_id}


@router.post("/compliance/stream/scan")
def stream_scan(
    payload: StreamScanRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    service = container.stream_moderation_service
    if payload.chunks is not None:
        return service.moderate_chunks(
            payload.chunks,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            chunk_type=payload.chunk_type,
        )
    result = service.moderate_text(
        payload.text or "",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        chunk_size=payload.chunk_size,
        chunk_type=payload.chunk_type,
    )
    return result
