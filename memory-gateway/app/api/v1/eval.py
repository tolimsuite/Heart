"""V3-4 optional offline evaluation / calibration / shadow endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.v1.deps import get_container
from app.application.contracts import CalibrationApplyRequest, OfflineEvalRunRequest
from app.domain.errors import ValidationError

router = APIRouter(tags=["eval"])


@router.post("/eval/offline-runs")
def create_offline_eval_run(
    payload: OfflineEvalRunRequest,
    container=Depends(get_container),
):
    return container.offline_eval_service.run(
        tenant_id=payload.tenant_id,
        payload=payload.model_dump(),
    )


@router.get("/eval/offline-runs")
def list_offline_eval_runs(
    tenant_id: str = "tenant_demo",
    limit: int = 50,
    container=Depends(get_container),
):
    return container.offline_eval_service.list(tenant_id, limit=limit)


@router.get("/eval/offline-runs/{run_id}")
def get_offline_eval_run(
    run_id: str,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    return container.offline_eval_service.get(run_id, tenant_id=tenant_id)


@router.get("/eval/compare")
def compare_offline_eval_runs(
    baseline_run_id: str,
    candidate_run_id: str,
    tenant_id: str | None = None,
    container=Depends(get_container),
):
    return container.offline_eval_service.compare(
        baseline_run_id,
        candidate_run_id,
        tenant_id=tenant_id,
    )


@router.get("/eval/shadow")
def list_shadow_eval_records(
    tenant_id: str = "tenant_demo",
    task_id: str | None = None,
    limit: int = 100,
    container=Depends(get_container),
):
    return container.shadow_eval_service.list(
        tenant_id, task_id=task_id, limit=limit
    )


@router.get("/calibration/suggestions")
def get_calibration_suggestions(
    tenant_id: str = "tenant_demo",
    refresh: bool = True,
    limit: int = 50,
    container=Depends(get_container),
):
    if refresh and bool(container.settings.threshold_calibration_enabled):
        container.calibration_service.generate_suggestions(tenant_id)
    return container.calibration_service.list_suggestions(
        tenant_id, limit=limit
    )


@router.post("/calibration/apply")
def apply_calibration_suggestion(
    payload: CalibrationApplyRequest,
    container=Depends(get_container),
):
    calibration_id = payload.calibration_id or payload.suggestion_id
    if not calibration_id:
        latest = container.calibration_service.list_suggestions(
            payload.tenant_id or "tenant_demo", limit=1
        ).get("latest")
        if latest:
            calibration_id = latest.get("id")
    if not calibration_id:
        raise ValidationError(
            "calibration_id is required",
            details={"required": ["calibration_id"]},
        )
    return container.calibration_service.apply(
        calibration_id,
        tenant_id=payload.tenant_id,
        reviewer=payload.reviewer,
        parameters=payload.parameters,
    )
