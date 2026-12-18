"""V4-4 storage tiering endpoints (tenant + RBAC)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.application.contracts import StorageArchiveActionRequest, StorageTieringRunRequest
from app.domain.errors import GatewayError

router = APIRouter(tags=["storage"])


@router.post("/storage/tiering/run")
def run_storage_tiering(
    payload: StorageTieringRunRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    return container.storage_tiering_service.run(
        tenant_id=identity.tenant_id,
        days=payload.days,
        dry_run=payload.dry_run,
        requested_by=identity.user_id,
    )


@router.get("/storage/tiering/status")
def storage_tiering_status(
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.storage_tiering_service.status(identity.tenant_id)


@router.post("/storage/tiering/restore")
def restore_storage_archive(
    payload: StorageArchiveActionRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    try:
        return container.storage_tiering_service.restore(
            tenant_id=identity.tenant_id,
            source_table=payload.source_table,
            source_id=payload.source_id,
            requested_by=identity.user_id,
        )
    except KeyError as exc:
        raise GatewayError(str(exc), code="storage_archive_not_found", status_code=404)
    except ValueError as exc:
        raise GatewayError(str(exc), code="storage_archive_invalid", status_code=400)


@router.post("/storage/tiering/archive/purge")
def purge_storage_archive(
    payload: StorageArchiveActionRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    try:
        return container.storage_tiering_service.purge_restored_archive(
            tenant_id=identity.tenant_id,
            source_table=payload.source_table,
            source_id=payload.source_id,
            requested_by=identity.user_id,
        )
    except KeyError as exc:
        raise GatewayError(str(exc), code="storage_archive_not_found", status_code=404)
    except ValueError as exc:
        raise GatewayError(str(exc), code="storage_archive_not_restored", status_code=409)
