from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.v1.deps import get_container, get_identity, get_original_query_value
from app.core.observability.snapshot import build_metrics_payload
from app.core.contracts import (
    AdminArtifactReconcileRequest,
    AdminProviderCredentialUpsert,
    ModelRegistryAuditListResponse,
    ModelRegistryDeleteResponse,
    ModelRegistryDetailResponse,
    ModelRegistryListResponse,
    ModelRegistryReloadResponse,
    ModelRegistryStatusRequest,
    ModelRegistryUpdateRequest,
    ModelRegistryValidationResponse,
)
from app.domain.models.model_registry import ModelEntry
from app.capabilities.governance.admin.righthand_integration import (
    build_righthand_integration_snapshot,
)

router = APIRouter(tags=["admin"])



@router.post("/admin/storage/reconcile-artifacts")
def reconcile_admin_artifact_objects(
    payload: AdminArtifactReconcileRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.artifact_object_reconciler.reconcile(
        payload.tenant_id,
        limit=payload.limit,
        repair_metadata=payload.repair_metadata,
        requested_by=identity.user_id,
    )






@router.post("/admin/alerts/dispatch")
def dispatch_admin_alert_notifications(
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    result = container.alert_notification_service.dispatch(
        build_metrics_payload(container)
    )
    return {"requested_by": identity.user_id, **result}


@router.get("/admin/provider-credentials")
def list_admin_provider_credentials(
    provider: str | None = None,
    container=Depends(get_container),
):
    return container.provider_credential_service.list_credentials(provider)


@router.put("/admin/provider-credentials/{env_name}")
def upsert_admin_provider_credential(
    env_name: str,
    payload: AdminProviderCredentialUpsert,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.provider_credential_service.upsert_credential(
        env_name,
        provider=payload.provider,
        secret_reference=payload.secret_reference,
        actor=identity.user_id,
    )


@router.delete("/admin/provider-credentials/{env_name}")
def remove_admin_provider_credential(
    env_name: str,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.provider_credential_service.remove_credential(
        env_name, actor=identity.user_id
    )


@router.get("/admin/model-registry", response_model=ModelRegistryListResponse)
def list_admin_model_registry(
    keyword: str | None = None,
    vendor: str | None = None,
    provider: str | None = None,
    modality: str | None = None,
    status: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    container=Depends(get_container),
):
    return container.model_registry_admin.list_entries(
        keyword=keyword,
        vendor=vendor,
        provider=provider,
        modality=modality,
        status=status,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/admin/model-registry/validate",
    response_model=ModelRegistryValidationResponse,
)
def validate_admin_model_registry_entry(
    payload: ModelEntry,
    mode: str = Query("create", pattern="^(create|update)$"),
    container=Depends(get_container),
):
    return container.model_registry_admin.validate_payload(
        payload.model_dump(mode="json", by_alias=True), mode=mode
    )


@router.post(
    "/admin/model-registry/reload",
    response_model=ModelRegistryReloadResponse,
)
def reload_admin_model_registry(
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.model_registry_admin.reload(
        actor=identity.user_id, tenant_id=identity.tenant_id
    )


@router.post(
    "/admin/model-registry/models",
    status_code=201,
    response_model=ModelRegistryDetailResponse,
)
def create_admin_model_registry_entry(
    payload: ModelEntry,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.model_registry_admin.create_entry(
        payload.model_dump(mode="json", by_alias=True),
        actor=identity.user_id,
        tenant_id=identity.tenant_id,
    )


@router.post(
    "/admin/model-registry/models/{route_key:path}/status",
    response_model=ModelRegistryDetailResponse,
)
def set_admin_model_registry_entry_status(
    route_key: str,
    payload: ModelRegistryStatusRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.model_registry_admin.set_status(
        route_key,
        payload.status,
        expected_revision=payload.expected_revision,
        actor=identity.user_id,
        tenant_id=identity.tenant_id,
    )


@router.put(
    "/admin/model-registry/models/{route_key:path}",
    response_model=ModelRegistryDetailResponse,
)
def update_admin_model_registry_entry(
    route_key: str,
    payload: ModelRegistryUpdateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.model_registry_admin.update_entry(
        route_key,
        payload.model.model_dump(mode="json", by_alias=True),
        expected_revision=payload.expected_revision,
        actor=identity.user_id,
        tenant_id=identity.tenant_id,
    )


@router.delete(
    "/admin/model-registry/models/{route_key:path}",
    response_model=ModelRegistryDeleteResponse,
)
def delete_admin_model_registry_entry(
    route_key: str,
    request: Request,
    expected_revision: int = Query(..., ge=0),
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.model_registry_admin.delete_entry(
        route_key,
        expected_revision=expected_revision,
        actor=identity.user_id,
        tenant_id=identity.tenant_id,
    )


@router.get(
    "/admin/model-registry/audit",
    response_model=ModelRegistryAuditListResponse,
)
def list_admin_model_registry_audit(
    request: Request,
    route_key: str | None = None,
    action: str | None = None,
    user_id: str | None = None,
    actor: str | None = None,
    created_from: str | None = None,
    created_to: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    container=Depends(get_container),
):
    identity = get_identity(request)
    if get_original_query_value(request, "user_id") is None:
        user_id = None
    return container.model_registry_admin.list_audit_entries(
        tenant_id=identity.tenant_id,
        route_key=route_key,
        action=action,
        user_id=user_id,
        actor=actor,
        created_from=created_from,
        created_to=created_to,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/admin/model-registry/{route_key:path}",
    response_model=ModelRegistryDetailResponse,
)
def get_admin_model_registry_entry(
    route_key: str,
    container=Depends(get_container),
):
    return container.model_registry_admin.get_entry(route_key)


@router.get("/admin/integration/righthand")
def get_righthand_integration(
    limit: int = Query(20, ge=1, le=100),
    container=Depends(get_container),
):
    return build_righthand_integration_snapshot(container, limit=limit)
