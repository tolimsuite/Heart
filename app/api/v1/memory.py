from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.api.v1.deps import get_container, get_identity
from app.api.v1.event_hooks import publish_event
from app.capabilities.governance.security.access import can_access_owned_resource
from app.domain.errors import NotFoundError
from app.core.contracts import (
    DedupReviewRequest,
    MemoryFeedbackRequest,
    MemoryRevokeRequest,
    MemorySearchRequest,
    MemoryUpdateRequest,
    MemoryWriteRequest,
)

router = APIRouter(tags=["memory"])


def _as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return dict(value)


def _require_memory_access(container: Any, identity: Any, memory_id: str) -> dict[str, Any]:
    memory = container.memory_service.get_memory(
        memory_id, tenant_id=identity.tenant_id
    )
    if not memory:
        raise NotFoundError("memory not found", details={"memory_id": memory_id})
    item = _as_dict(memory)
    if not can_access_owned_resource(
        identity,
        tenant_id=item.get("tenant_id"),
        owner_user_id=item.get("user_id"),
    ):
        raise NotFoundError("memory not found", details={"memory_id": memory_id})
    return item


@router.post("/memory/search")
def search_memory(
    payload: MemorySearchRequest, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    recall_top_k = min(50, payload.top_k * 4) if payload.modality else payload.top_k
    refs = container.memory_service.recall(
        query=payload.query,
        tenant_id=identity.tenant_id,
        user_id=payload.user_id,
        project_id=payload.project_id,
        canvas_id=payload.canvas_id,
        scope=payload.scope,
        memory_types=payload.memory_types,
        top_k=recall_top_k,
        valid_time=payload.valid_time,
        transaction_time=payload.transaction_time,
        time_range=payload.time_range,
        include_history=payload.include_history,
    )
    items = []
    for ref in refs:
        item = _as_dict(ref)
        item["lineage"] = container.memory_service.get_lineage(
            item["memory_id"], tenant_id=identity.tenant_id
        )
        if payload.modality:
            actual = str((item.get("metadata") or {}).get("modality") or "").casefold()
            if actual != payload.modality.strip().casefold():
                continue
        items.append(item)
    if payload.modality:
        items = items[: payload.top_k]
    if payload.entity_name or payload.entity_type or payload.relation_type:
        kg = getattr(container, "knowledge_graph_service", None)
        allowed_ids = kg.filter_memory_ids(
            identity.tenant_id,
            entity_name=payload.entity_name,
            entity_type=payload.entity_type,
            relation_type=payload.relation_type,
        ) if kg is not None else set()
        items = [item for item in items if item.get("memory_id") in allowed_ids]
    return {
        "query": payload.query,
        "count": len(items),
        "memory_refs": items,
        "items": items,
    }


@router.post("/memory/write")
def write_memory(
    payload: MemoryWriteRequest, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    metadata = dict(payload.metadata or {})
    for field_name in ("modality", "asset_type", "asset_uri", "artifact_id"):
        value = getattr(payload, field_name)
        if value is not None and field_name not in metadata:
            metadata[field_name] = value
    if payload.entity_names:
        metadata.setdefault("entity_names", list(payload.entity_names))
    if payload.relations:
        metadata.setdefault("relations", list(payload.relations))
    result = container.memory_service.write(
        content=payload.content,
        tenant_id=identity.tenant_id,
        user_id=payload.user_id,
        project_id=payload.project_id,
        canvas_id=payload.canvas_id,
        memory_type=payload.memory_type,
        scope=payload.scope,
        title=payload.title,
        metadata=metadata,
        source_type=payload.source_type,
        source_id=payload.source_id,
        file_sha256=payload.file_sha256,
    )
    output = _as_dict(result)
    memory = output.get("memory") or {}
    kg = getattr(container, "knowledge_graph_service", None)
    if memory and kg is not None and getattr(kg, "enabled", False):
        memory_id = memory.get("id")
        for name in (payload.entity_names or []):
            try:
                kg.upsert_entity(
                    tenant_id=identity.tenant_id,
                    name=str(name),
                    entity_type=str(payload.asset_type or payload.modality or "thing"),
                    description=str(payload.title or ""),
                    properties={"memory_id": memory_id, "modality": payload.modality},
                    project_id=payload.project_id,
                    canvas_id=payload.canvas_id,
                    memory_id=memory_id,
                )
            except Exception:
                pass
        for relation in (payload.relations or []):
            if not isinstance(relation, dict):
                continue
            try:
                kg.upsert_relation(
                    tenant_id=identity.tenant_id,
                    source=relation.get("source"),
                    target=relation.get("target"),
                    source_entity_id=relation.get("source_entity_id"),
                    target_entity_id=relation.get("target_entity_id"),
                    relation_type=str(relation.get("relation_type") or relation.get("type") or "related_to"),
                    weight=float(relation.get("weight") or 1.0),
                    properties=relation.get("properties") or {},
                    memory_id=memory_id,
                )
            except Exception:
                pass
    evaluation = output.get("evaluation") or {}
    candidate = output.get("candidate") or {}
    if output.get("written") and memory:
        publish_event(
            container,
            "memory.written",
            tenant_id=identity.tenant_id,
            user_id=payload.user_id,
            project_id=payload.project_id,
            canvas_id=payload.canvas_id,
            payload={
                "memory_id": memory.get("id"),
                "memory_type": memory.get("memory_type"),
                "scope": memory.get("scope"),
                "status": memory.get("status"),
                "source_type": payload.source_type,
                "source_id": payload.source_id,
            },
            source="memory-api",
        )
    else:
        publish_event(
            container,
            "memory.quarantined",
            tenant_id=identity.tenant_id,
            user_id=payload.user_id,
            project_id=payload.project_id,
            canvas_id=payload.canvas_id,
            payload={
                "candidate_id": candidate.get("id"),
                "memory_type": evaluation.get("memory_type") or payload.memory_type,
                "scope": evaluation.get("scope") or payload.scope,
                "decision": evaluation.get("decision"),
                "reason": evaluation.get("reason") or output.get("skipped_reason"),
            },
            source="memory-api",
        )
    dedup = output.get("dedup") or {}
    if dedup.get("decision") in {"duplicate", "suspected_duplicate"}:
        publish_event(
            container,
            "dedup.suspected",
            tenant_id=identity.tenant_id,
            user_id=payload.user_id,
            project_id=payload.project_id,
            canvas_id=payload.canvas_id,
            payload={
                "relation_id": dedup.get("relation_id"),
                "decision": dedup.get("decision"),
                "level": dedup.get("level"),
                "similarity": dedup.get("similarity"),
                "candidate_type": dedup.get("candidate_type"),
                "candidate_id": dedup.get("candidate_id"),
            },
            source="memory-api",
        )
    return output


@router.get("/memory/metrics/summary")
def memory_metrics(
    request: Request,
    tenant_id: str = "tenant_demo",
    container=Depends(get_container),
):
    tenant_id = get_identity(request).tenant_id
    return container.memory_service.metrics(tenant_id)


@router.get("/memory/candidates")
def list_memory_candidates(
    request: Request,
    tenant_id: str = "tenant_demo",
    status: str = "pending",
    limit: int = 50,
    container=Depends(get_container),
):
    tenant_id = get_identity(request).tenant_id
    return {
        "items": container.memory_service.list_candidates(tenant_id, status, limit),
    }


@router.post("/memory/candidates/{candidate_id}/promote")
def promote_memory_candidate(
    candidate_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    try:
        memory = container.memory_service.promote_candidate(
            candidate_id, tenant_id=identity.tenant_id
        )
    except ValueError:
        raise NotFoundError(
            "memory candidate not found", details={"candidate_id": candidate_id}
        )
    output = _as_dict(memory)
    publish_event(
        container,
        "memory.promoted",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        project_id=output.get("project_id"),
        canvas_id=output.get("canvas_id"),
        payload={
            "memory_id": output.get("id"),
            "candidate_id": candidate_id,
            "memory_type": output.get("memory_type"),
            "scope": output.get("scope"),
        },
        source="memory-api",
    )
    return output


@router.post("/memory/revoke")
def revoke_memory_writes(
    payload: MemoryRevokeRequest, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    result = container.memory_service.revoke_writes(
        tenant_id=identity.tenant_id,
        task_id=payload.task_id,
        batch_id=payload.batch_id,
    )
    numeric = {
        key: value
        for key, value in (result or {}).items()
        if isinstance(value, (int, float, bool))
    }
    publish_event(
        container,
        "memory.revoked",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        payload={
            "task_id": payload.task_id,
            "batch_id": payload.batch_id,
            **numeric,
        },
        source="memory-api",
    )
    return result


@router.get("/memory/{memory_id}")
def get_memory(
    memory_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    return _require_memory_access(container, identity, memory_id)


@router.get("/memory/{memory_id}/lineage")
def get_memory_lineage(
    memory_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    memory = _require_memory_access(container, identity, memory_id)
    return {
        "memory_id": memory_id,
        "memory": memory,
        "lineage": container.memory_service.get_lineage(
            memory_id, tenant_id=identity.tenant_id
        ),
    }


@router.patch("/memory/{memory_id}")
def update_memory(
    memory_id: str,
    payload: MemoryUpdateRequest,
    request: Request,
    container=Depends(get_container),
):
    identity = get_identity(request)
    _require_memory_access(container, identity, memory_id)
    try:
        memory = container.memory_service.update_merge(
            memory_id, payload.content, tenant_id=identity.tenant_id
        )
    except (ValueError, KeyError):
        raise NotFoundError("memory not found", details={"memory_id": memory_id})
    return _as_dict(memory)


@router.delete("/memory/{memory_id}")
def forget_memory(
    memory_id: str, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    _require_memory_access(container, identity, memory_id)
    try:
        memory = container.memory_service.forget(
            memory_id, tenant_id=identity.tenant_id
        )
    except (ValueError, KeyError):
        raise NotFoundError("memory not found", details={"memory_id": memory_id})
    output = _as_dict(memory)
    publish_event(
        container,
        "memory.forgotten",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        payload={
            "memory_id": memory_id,
            "status": output.get("status"),
            "memory_type": output.get("memory_type"),
        },
        source="memory-api",
    )
    return output


@router.post("/dedup/review")
def review_dedup(
    payload: DedupReviewRequest, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    relation = container.memory_service.review_dedup(
        payload.relation_id,
        payload.decision,
        payload.note,
        tenant_id=identity.tenant_id,
    )
    if not relation:
        raise NotFoundError(
            "dedup relation not found", details={"relation_id": payload.relation_id}
        )
    publish_event(
        container,
        "dedup.reviewed",
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        payload={
            "relation_id": payload.relation_id,
            "decision": payload.decision,
            "reviewed_decision": relation.get("reviewed_decision"),
        },
        source="dedup-review",
    )
    return relation


@router.post("/memory/feedback")
def submit_memory_feedback(
    payload: MemoryFeedbackRequest, request: Request, container=Depends(get_container)
):
    identity = get_identity(request)
    return container.memory_service.feedback(
        task_id=payload.task_id,
        feedback=payload.feedback,
        memory_id=payload.memory_id,
        tenant_id=identity.tenant_id,
        detail=payload.detail,
    )
