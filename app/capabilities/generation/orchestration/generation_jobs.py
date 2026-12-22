from __future__ import annotations

import json
from typing import Any

from app.capabilities.generation.orchestration.lifecycle_events import (
    build_generation_event_record,
    publish_generation_finished,
    publish_generation_running,
    publish_generation_submitted,
)
from app.core.contracts import GenerationTaskRequest
from app.core.observability.logging import log_event, set_trace_id
from app.core.observability.tracing import bind_trace_context
from app.domain.errors import GatewayError
from app.domain.ids import iso_now, new_id


class GenerationJobService:
    job_type = "generation"

    def __init__(
        self,
        *,
        task_repository: Any,
        task_engine: Any,
        orchestrator: Any,
        settings: Any,
        audit: Any | None = None,
        watermark_service: Any | None = None,
        event_bus: Any | None = None,
        outbox_service: Any | None = None,
    ) -> None:
        self.tasks = task_repository
        self.engine = task_engine
        self.orchestrator = orchestrator
        self.settings = settings
        self.audit = audit
        self.watermark_service = watermark_service
        self.event_bus = event_bus
        self.outbox_service = outbox_service

    def submit(self, request: GenerationTaskRequest) -> dict[str, Any]:
        if not bool(getattr(self.engine, "durable", False)) or not callable(
            getattr(self.engine, "enqueue", None)
        ):
            raise GatewayError(
                "asynchronous generation requires a durable task engine",
                code="async_generation_unavailable",
                status_code=409,
                details={"task_engine": str(getattr(self.engine, "mode", "unknown"))},
            )
        task_id = new_id("task")
        trace_id = new_id("trace")
        request_payload = request.model_dump(mode="json")
        task_input = {
            "trace_id": trace_id,
            "project_id": request.project_id,
            "canvas_id": request.canvas_id,
            "options": dict(request.options or {}),
        }
        accepted = {
            "task_id": task_id,
            "trace_id": trace_id,
            "status": "queued",
            "execution_mode": str(getattr(self.engine, "mode", "durable")),
            "accepted": True,
            "poll_url": f"/api/v1/tasks/{task_id}",
        }
        db = getattr(self.tasks, "db", None)
        transaction = getattr(db, "transaction", None)
        submission: dict[str, Any] | None = None
        try:
            if callable(transaction):
                with transaction():
                    self.tasks.create(
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        task_type="generation",
                        status="queued",
                        pipeline_version="generation-pipeline-v1",
                        trigger_type="initial",
                        input_data=task_input,
                        task_id=task_id,
                    )
                    submission = self.engine.enqueue(
                        task_id,
                        self.job_type,
                        {"request": request_payload, "trace_id": trace_id},
                    )
                    self._enqueue_submitted_events(request=request, accepted=accepted)
            else:
                self.tasks.create(
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    task_type="generation",
                    status="queued",
                    pipeline_version="generation-pipeline-v1",
                    trigger_type="initial",
                    input_data=task_input,
                    task_id=task_id,
                )
                submission = self.engine.enqueue(
                    task_id,
                    self.job_type,
                    {"request": request_payload, "trace_id": trace_id},
                )
                self._enqueue_submitted_events(request=request, accepted=accepted)
        except Exception as exc:
            self._audit(
                "generation.async.enqueue_failed",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                task_id=task_id,
                trace_id=trace_id,
                detail={"reason": type(exc).__name__},
            )
            raise
        if submission is None:
            raise GatewayError(
                "generation task could not be queued",
                code="task_enqueue_rejected",
                status_code=409,
                details={"task_id": task_id},
            )
        if not bool(submission.get("accepted", True)):
            raise GatewayError(
                "generation task could not be queued",
                code="task_enqueue_rejected",
                status_code=409,
                details={"task_id": task_id},
            )
        self._audit(
            "generation.async.submitted",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            task_id=task_id,
            trace_id=trace_id,
            detail={"execution_mode": accepted["execution_mode"]},
        )
        if self.outbox_service is not None:
            self._dispatch_outbox_events()
        else:
            publish_generation_submitted(
                self.event_bus,
                tenant_id=request.tenant_id,
                request=request,
                result=accepted,
                queued=True,
            )
        return accepted

    def run_durable_job(
        self, task: dict[str, Any], payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        payload = dict(payload or {})
        trace_id = str(payload.get("trace_id") or task.get("trace_id") or task.get("id") or "")
        with bind_trace_context(trace_id):
            return self._run_durable_job_impl(task, payload, trace_id)

    def _run_durable_job_impl(
        self, task: dict[str, Any], payload: dict[str, Any], trace_id: str
    ) -> dict[str, Any]:
        task_id = str(task.get("id") or "")
        trace_id = str(payload.get("trace_id") or task.get("trace_id") or task_id)
        set_trace_id(trace_id)
        try:
            request = GenerationTaskRequest.model_validate(payload.get("request") or {})
        except Exception as exc:
            raise GatewayError(
                "stored generation request is invalid",
                code="invalid_generation_job",
                status_code=422,
                details={"task_id": task_id},
            ) from exc
        if str(request.tenant_id) != str(task.get("tenant_id") or ""):
            raise GatewayError(
                "generation task tenant does not match its request",
                code="generation_task_tenant_mismatch",
                status_code=403,
                details={"task_id": task_id},
            )
        recovered = self._recover_completed_result(task_id)
        if recovered is not None:
            self._apply_watermark(request=request, result=recovered)
            self._audit(
                "generation.async.recovered",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                task_id=task_id,
                trace_id=trace_id,
                detail={"source": "generation_task"},
            )
            return recovered
        publish_generation_running(
            self.event_bus,
            tenant_id=request.tenant_id,
            request=request,
            result={"task_id": task_id, "trace_id": trace_id, "status": "running"},
        )
        self._audit(
            "generation.async.started",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            task_id=task_id,
            trace_id=trace_id,
            detail={"attempt": int(task.get("attempts") or 0)},
        )
        try:
            result = self.orchestrator.run_generation(
                request,
                task_id=task_id,
                trace_id=trace_id,
                managed_task=True,
            )
        except GatewayError as exc:
            failure = {
                "task_id": task_id,
                "trace_id": trace_id,
                "status": "failed",
                "error": exc.to_dict(),
                "failure_detail": exc.to_dict(),
            }
            publish_generation_finished(
                self.event_bus,
                tenant_id=request.tenant_id,
                request=request,
                result=failure,
            )
            return failure
        if str(result.get("status") or "").casefold() == "polling":
            self._audit(
                "generation.async.polling",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                task_id=task_id,
                trace_id=trace_id,
                detail={
                    "provider": str(result.get("provider") or ""),
                    "provider_task_id": str(result.get("provider_task_id") or ""),
                },
            )
            return result
        self._apply_watermark(request=request, result=result)
        publish_generation_finished(
            self.event_bus,
            tenant_id=request.tenant_id,
            request=request,
            result=result,
        )
        return result

    def reconcile_pending(self, *, limit: int = 20) -> dict[str, Any]:
        pending_store = getattr(self.orchestrator, "pending_store", None)
        db = getattr(self.tasks, "db", None)
        if pending_store is None or db is None:
            return {"checked": 0, "requeued": 0}
        checked = 0
        requeued = 0
        for pending in pending_store.list_waiting(limit):
            task_id = str(pending.get("task_id") or "")
            task = self.tasks.get(task_id)
            if not task or str(task.get("status") or "") != "polling":
                continue
            job = db.fetchone(
                "SELECT state FROM task_queue_job WHERE task_id = ?", (task_id,)
            )
            if not job or str(job.get("state") or "") != "polling":
                continue
            checked += 1
            now = iso_now()
            updated = db.fetchone(
                "UPDATE task_queue_job SET state = 'queued', available_at = ?, "
                "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, "
                "lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE task_id = ? AND state = 'polling' RETURNING task_id",
                (now, now, task_id),
            )
            if updated is not None:
                requeued += 1
        if requeued and callable(getattr(self.engine, "wake", None)):
            self.engine.wake()
        return {"checked": checked, "requeued": requeued}

    def _enqueue_submitted_events(
        self, *, request: GenerationTaskRequest, accepted: dict[str, Any]
    ) -> None:
        if self.outbox_service is None:
            return
        for event_type in ("task.created", "task.queued"):
            record = build_generation_event_record(
                event_type,
                tenant_id=request.tenant_id,
                request=request,
                result=accepted,
            )
            self.outbox_service.enqueue(
                tenant_id=request.tenant_id,
                topic="event.publish",
                payload=record,
                aggregate_type="task",
                aggregate_id=str(accepted["task_id"]),
                idempotency_key=f"generation:{accepted['task_id']}:{event_type}",
            )

    def _publish_outbox_event(self, message: dict[str, Any]) -> None:
        record = dict(message.get("payload") or {})
        event_type = record.pop("event_type", None)
        if not event_type or self.event_bus is None:
            raise RuntimeError("event outbox handler is not configured")
        published = self.event_bus.publish(str(event_type), **record)
        if published is None:
            raise RuntimeError("event bus rejected outbox event")

    def _dispatch_outbox_events(self) -> None:
        if self.outbox_service is None:
            return
        self.outbox_service.dispatch_pending(
            {"event.publish": self._publish_outbox_event},
            limit=10,
            backoff_seconds=0.0,
        )

    def _recover_completed_result(self, task_id: str) -> dict[str, Any] | None:
        db = getattr(self.tasks, "db", None)
        fetchone = getattr(db, "fetchone", None)
        if not callable(fetchone):
            return None
        row = fetchone(
            "SELECT result_json FROM generation_task WHERE task_id = ?",
            (task_id,),
        )
        if not row or not row.get("result_json"):
            return None
        try:
            result = json.loads(row["result_json"])
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(result, dict) or str(result.get("task_id") or "") != task_id:
            return None
        if str(result.get("status") or "") not in {
            "succeeded",
            "succeeded_with_suspect",
            "partial",
            "failed_quality_gate",
        }:
            return None
        return result

    def _apply_watermark(self, *, request: GenerationTaskRequest, result: dict[str, Any]) -> None:
        if self.watermark_service is None:
            return
        watermark_db = getattr(self.watermark_service, "db", None)
        fetchone = getattr(watermark_db, "fetchone", None)
        if callable(fetchone):
            existing = fetchone(
                "SELECT id FROM aigc_provenance WHERE tenant_id = ? AND task_id = ?",
                (request.tenant_id, str(result.get("task_id") or "")),
            )
            if existing is not None:
                return
        telemetry = result.get("provider_telemetry") or {}
        try:
            self.watermark_service.apply_to_response(
                tenant_id=request.tenant_id,
                task_id=str(result.get("task_id") or ""),
                response=result,
                provider=telemetry.get("provider"),
                model=telemetry.get("model"),
                harness_version=result.get("harness_version"),
                memory_refs=result.get("memory_refs") or [],
            )
        except Exception as exc:
            log_event(
                "generation.async.watermark_failed",
                level="error",
                task_id=result.get("task_id"),
                error_type=type(exc).__name__,
            )

    def _audit(
        self,
        action: str,
        *,
        tenant_id: str,
        user_id: str,
        task_id: str,
        trace_id: str,
        detail: dict[str, Any],
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id,
                user_id=user_id,
                trace_id=trace_id,
                resource_type="task",
                resource_id=task_id,
                detail=detail,
            )
        except Exception as exc:
            log_event(
                "generation.async.audit_failed",
                level="warning",
                action=action,
                task_id=task_id,
                error_type=type(exc).__name__,
            )


__all__ = ["GenerationJobService"]
