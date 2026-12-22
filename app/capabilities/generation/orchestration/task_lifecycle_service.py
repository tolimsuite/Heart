"""V5-1 task cancellation application service (tenant-scoped, engine-agnostic)."""
from __future__ import annotations

from typing import Any

from app.domain.errors import GatewayError, NotFoundError

# Task statuses that may still transition to canceled. Other values are treated
# as terminal (including both 'success' and 'succeeded' used by different engines).
CANCELABLE_TASK_STATES = frozenset({"pending", "queued", "running", "polling"})


class TaskLifecycleService:
    """Coordinate cancellation state; the engine owns worker-level semantics."""

    def __init__(
        self,
        *,
        task_repository: Any,
        task_engine: Any,
        audit: Any | None = None,
    ) -> None:
        self.tasks = task_repository
        self.engine = task_engine
        self.audit = audit

    def request_cancel(
        self,
        task_id: str,
        *,
        tenant_id: str,
        user_id: str | None = None,
        privileged: bool = True,
    ) -> dict[str, Any]:
        task = self.tasks.get(task_id)
        if not task or str(task.get("tenant_id")) != str(tenant_id):
            raise NotFoundError("task not found", details={"task_id": task_id})
        if not privileged and str(task.get("user_id") or "") != str(user_id or ""):
            raise NotFoundError("task not found", details={"task_id": task_id})
        current = str(task.get("status") or "")
        if current == "canceled":
            return {
                "task": task,
                "previous_status": current,
                "changed": False,
                "replayed": True,
                "canceled": True,
            }
        if current not in CANCELABLE_TASK_STATES:
            self._reject(task, tenant_id, user_id, current, "task_not_cancelable")
            raise GatewayError(
                "task is already in a terminal state",
                code="task_not_cancelable",
                status_code=409,
                details={"task_id": task_id, "status": current},
            )
        cancel = getattr(self.engine, "cancel", None)
        if not callable(cancel):
            self._reject(task, tenant_id, user_id, current, "task_cancel_unsupported")
            raise GatewayError(
                "task cancellation is not supported by the current task engine",
                code="task_cancel_unsupported",
                status_code=409,
                details={
                    "task_id": task_id,
                    "status": current,
                    "task_engine": str(getattr(self.engine, "mode", "unknown")),
                },
            )

        cancel_task = getattr(self.engine, "cancel_task", None)
        applied = False
        if callable(cancel_task):
            outcome = cancel_task(task_id) or {}
            updated = outcome.get("task") or self.tasks.get(task_id) or {}
            applied = bool(outcome.get("applied"))
        else:
            updated = cancel(task_id) or self.tasks.get(task_id) or {}
            applied = str(updated.get("status") or "") == "canceled"
        new_status = str(updated.get("status") or "")
        if not applied and new_status == "canceled":
            # A concurrent request won the race between our read and the engine
            # call. This request is an idempotent replay, not a second cancel.
            return {
                "task": updated,
                "previous_status": current,
                "changed": False,
                "replayed": True,
                "canceled": True,
            }
        if not applied:
            self._reject(task, tenant_id, user_id, new_status or current, "task_not_cancelable")
            raise GatewayError(
                "task is already in a terminal state",
                code="task_not_cancelable",
                status_code=409,
                details={"task_id": task_id, "status": new_status or current},
            )
        return {
            "task": updated,
            "previous_status": current,
            "changed": True,
            "replayed": False,
            "canceled": True,
        }

    def _reject(
        self,
        task: dict[str, Any],
        tenant_id: str,
        user_id: str | None,
        status: str,
        reason: str,
    ) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                "task.cancel.rejected",
                tenant_id=str(tenant_id),
                user_id=str(user_id or task.get("user_id") or "unknown"),
                trace_id=str(task.get("trace_id") or task.get("id") or "task"),
                resource_type="task",
                resource_id=str(task.get("id") or ""),
                status="rejected",
                detail={"reason": reason, "status": status},
            )
        except Exception:
            pass


__all__ = ["CANCELABLE_TASK_STATES", "TaskLifecycleService"]
