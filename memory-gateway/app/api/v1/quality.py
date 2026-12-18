from __future__ import annotations

from fastapi import APIRouter, Body, Depends

from app.api.v1.deps import get_container
from app.api.v1.event_hooks import publish_event
from app.application.contracts import QualityReviewDecisionRequest
from app.domain.errors import ValidationError

router = APIRouter(tags=["quality"])


@router.get("/quality/reviews")
def list_quality_reviews(
    tenant_id: str = "tenant_demo",
    limit: int = 100,
    kind: str | None = None,
    container=Depends(get_container),
):
    """V2-4 additive read-only endpoint: fail/suspect/quarantine review queue."""

    return container.review_queue.list(tenant_id, limit=limit, kind=kind)


@router.get("/quality/reviews/actions")
def list_quality_review_actions(
    tenant_id: str = "tenant_demo",
    limit: int = 100,
    container=Depends(get_container),
):
    return container.review_decision_service.list_actions(
        tenant_id, limit=limit
    )


def _publish_review_events(container, tenant_id, reviewer, kind, item_id, result):
    publish_event(
        container,
        "quality.reviewed",
        tenant_id=tenant_id,
        user_id=reviewer,
        payload={
            "review_id": result.get("review_id"),
            "kind": kind,
            "item_id": item_id,
            "previous_decision": result.get("previous_decision"),
            "new_decision": result.get("new_decision"),
            "task_id": result.get("task_id"),
        },
        source="quality-review",
    )
    if kind == "dedup_relation":
        publish_event(
            container,
            "dedup.reviewed",
            tenant_id=tenant_id,
            user_id=reviewer,
            payload={
                "relation_id": item_id,
                "decision": result.get("new_decision"),
                "reviewed_decision": result.get("new_decision"),
            },
            source="quality-review",
        )


@router.post("/quality/reviews")
def decide_quality_review(
    payload: QualityReviewDecisionRequest,
    container=Depends(get_container),
):
    effective_kind = payload.kind or payload.review_kind
    effective_item = payload.item_id or payload.review_id or payload.id
    if not effective_kind or not effective_item:
        raise ValidationError(
            "kind and item_id are required",
            details={"required": ["kind", "item_id"]},
        )
    result = container.review_decision_service.decide(
        tenant_id=payload.tenant_id,
        kind=effective_kind,
        item_id=effective_item,
        decision=payload.decision,
        reviewer=payload.reviewer,
        reason=payload.reason,
        detail=payload.detail,
    )
    _publish_review_events(
        container,
        payload.tenant_id,
        payload.reviewer,
        effective_kind,
        effective_item,
        result,
    )
    return result


@router.post("/quality/reviews/{item_id}/decision")
@router.post("/quality/reviews/{item_id}")
def decide_quality_review_by_id(
    item_id: str,
    payload: QualityReviewDecisionRequest | None = Body(default=None),
    kind: str | None = None,
    tenant_id: str | None = None,
    decision: str | None = None,
    reviewer: str | None = None,
    reason: str | None = None,
    container=Depends(get_container),
):
    payload = payload or QualityReviewDecisionRequest(
        decision=decision or ""
    )
    effective_kind = kind or payload.kind or payload.review_kind
    if not effective_kind:
        raise ValidationError(
            "kind is required (query parameter or JSON field)",
            details={"required": ["kind"]},
        )
    effective_decision = decision or payload.decision
    if not effective_decision:
        raise ValidationError(
            "decision is required (query parameter or JSON field)",
            details={"required": ["decision"]},
        )
    effective_tenant = tenant_id or payload.tenant_id
    effective_reviewer = reviewer or payload.reviewer
    result = container.review_decision_service.decide(
        tenant_id=effective_tenant,
        kind=effective_kind,
        item_id=item_id,
        decision=effective_decision,
        reviewer=effective_reviewer,
        reason=reason if reason is not None else payload.reason,
        detail=payload.detail,
    )
    _publish_review_events(
        container,
        effective_tenant,
        effective_reviewer,
        effective_kind,
        item_id,
        result,
    )
    return result
