"""V4-4 knowledge graph endpoints (tenant + RBAC, local fallback)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.application.contracts import (
    KnowledgeGraphEntityRequest,
    KnowledgeGraphRelationRequest,
)
from app.domain.errors import GatewayError

router = APIRouter(tags=["knowledge_graph"])


@router.get("/knowledge-graph/entities/{entity_id}/neighbors")
def knowledge_graph_neighbors(
    entity_id: str,
    request: Request,
    depth: int = 1,
    limit: int = 100,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.knowledge_graph_service.neighbors(
        identity.tenant_id, entity_id, depth=depth, limit=limit
    )


@router.post("/knowledge-graph/entities")
def create_entity(
    payload: KnowledgeGraphEntityRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    return container.knowledge_graph_service.upsert_entity(
        tenant_id=identity.tenant_id,
        name=payload.name,
        entity_type=payload.entity_type,
        description=payload.description,
        properties=payload.properties,
        project_id=payload.project_id,
        canvas_id=payload.canvas_id,
        memory_id=payload.memory_id,
    )


@router.post("/knowledge-graph/relations")
def create_relation(
    payload: KnowledgeGraphRelationRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    if payload.tenant_id and payload.tenant_id != identity.tenant_id:
        raise GatewayError("tenant access forbidden", code="tenant_forbidden", status_code=403)
    return container.knowledge_graph_service.upsert_relation(
        tenant_id=identity.tenant_id,
        source_entity_id=payload.source_entity_id,
        target_entity_id=payload.target_entity_id,
        source=payload.source,
        target=payload.target,
        relation_type=payload.relation_type,
        weight=payload.weight,
        properties=payload.properties,
        memory_id=payload.memory_id,
    )


@router.get("/knowledge-graph/search")
def search_knowledge_graph(
    request: Request,
    query: str | None = None,
    q: str | None = None,
    entity_type: str | None = None,
    relation_type: str | None = None,
    entity_name: str | None = None,
    limit: int = 50,
    container=Depends(get_container),
):
    identity = get_identity(request)
    return container.knowledge_graph_service.search(
        identity.tenant_id,
        query=query or q,
        entity_type=entity_type,
        relation_type=relation_type,
        entity_name=entity_name,
        limit=limit,
    )
