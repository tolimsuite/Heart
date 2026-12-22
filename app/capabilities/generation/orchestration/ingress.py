from __future__ import annotations

from dataclasses import dataclass

from app.core.config.settings import Settings
from app.domain.ids import iso_now, new_id
from app.domain.ports import AuditPort, DatabasePort
from app.core.observability.logging import log_event


@dataclass
class RequestContext:
    tenant_id: str
    user_id: str
    trace_id: str
    task_id: str


class IngressGateway:
    """V1 ingress: identity upsert, request context and audit. Auth/RBAC later."""

    def __init__(self, db: DatabasePort, settings: Settings, audit: AuditPort) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit

    def ensure_principal(self, tenant_id: str, user_id: str) -> None:
        tenant_id = tenant_id.strip() or self.settings.default_tenant_id
        user_id = user_id.strip() or self.settings.default_user_id
        now = iso_now()
        tenant = self.db.fetchone("SELECT id FROM tenant WHERE id = ?", (tenant_id,))
        if not tenant:
            self.db.execute(
                "INSERT INTO tenant (id, name, created_at) VALUES (?, ?, ?)",
                (tenant_id, tenant_id, now),
            )
        user_row = self.db.fetchone("SELECT id FROM user WHERE id = ?", (user_id,))
        if not user_row:
            self.db.execute(
                """
                INSERT INTO user (id, tenant_id, name, email, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, tenant_id, user_id, None, now),
            )

    def begin(
        self,
        *,
        tenant_id: str,
        user_id: str,
        operation: str,
        task_id: str | None = None,
        trace_id: str | None = None,
    ) -> RequestContext:
        self.ensure_principal(tenant_id, user_id)
        context = RequestContext(
            tenant_id=tenant_id,
            user_id=user_id,
            trace_id=trace_id or new_id("trace"),
            task_id=task_id or new_id("task"),
        )
        self.audit.log(
            "gateway.request.accepted",
            tenant_id=tenant_id,
            user_id=user_id,
            trace_id=context.trace_id,
            resource_type="operation",
            resource_id=context.task_id,
            detail={"operation": operation},
        )
        log_event(
            "gateway.request.accepted",
            trace_id=context.trace_id,
            operation=operation,
            task_id=context.task_id,
        )
        return context
