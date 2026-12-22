from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.core.observability.snapshot import build_metrics_payload
from app.core.contracts import (
    AdminArtifactReconcileRequest,
    AdminProviderCredentialUpsert,
    AdminMemberCreate,
    AdminMemberUpdate,
    AdminTenantCreate,
    AdminTenantUpdate,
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


@router.get("/admin/tenants")
def list_admin_tenants(
    limit: int = 100,
    offset: int = 0,
    container=Depends(get_container),
):
    return container.tenant_admin.list_tenants(limit=limit, offset=offset)


@router.post("/admin/tenants")
def create_admin_tenant(
    payload: AdminTenantCreate,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.tenant_admin.create_tenant(
        tenant_id=payload.tenant_id, name=payload.name, actor=identity.user_id
    )


@router.get("/admin/tenants/{tenant_id}")
def get_admin_tenant(tenant_id: str, container=Depends(get_container)):
    return container.tenant_admin.get_tenant(tenant_id)


@router.patch("/admin/tenants/{tenant_id}")
def update_admin_tenant(
    tenant_id: str,
    payload: AdminTenantUpdate,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.tenant_admin.update_tenant(
        tenant_id, name=payload.name, actor=identity.user_id
    )


@router.get("/admin/tenants/{tenant_id}/members")
def list_admin_members(
    tenant_id: str,
    limit: int = 100,
    offset: int = 0,
    container=Depends(get_container),
):
    return container.tenant_admin.list_members(
        tenant_id, limit=limit, offset=offset
    )


@router.post("/admin/tenants/{tenant_id}/members")
def create_admin_member(
    tenant_id: str,
    payload: AdminMemberCreate,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.tenant_admin.create_member(
        tenant_id,
        user_id=payload.user_id,
        name=payload.name,
        email=payload.email,
        actor=identity.user_id,
    )


@router.patch("/admin/tenants/{tenant_id}/members/{user_id}")
def update_admin_member(
    tenant_id: str,
    user_id: str,
    payload: AdminMemberUpdate,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.tenant_admin.update_member(
        tenant_id,
        user_id,
        name=payload.name,
        email=payload.email,
        actor=identity.user_id,
        update_email="email" in payload.model_fields_set,
    )
