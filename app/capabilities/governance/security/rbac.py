"""V4-1 RBAC permission matrix and route-to-permission mapping."""

from __future__ import annotations

ROLES: tuple[str, ...] = ("owner", "admin", "editor", "viewer", "auditor")

READ_PERMISSIONS = {
    "models:read",
    "provider:read",
    "harness:read",
    "quota:read",
    "billing:read",
    "video:read",
    "task:read",
    "memory:read",
    "quality:read",
    "eval:read",
    "calibration:read",
    "events:read",
    "webhooks:read",
    "compliance:read",
    "policies:read",
    "storage:read",
    "knowledge_graph:read",
}

ALL_PERMISSIONS = READ_PERMISSIONS | {
    "generation:submit",
    "upstream:relay",
    "video:submit",
    "task:cancel",
    "memory:write",
    "memory:review",
    "quality:review",
    "eval:write",
    "calibration:apply",
    "harness:manage",
    "apikey:read",
    "apikey:manage",
    "provider:callback",
    "events:manage",
    "webhooks:manage",
    "compliance:manage",
    "policies:manage",
    "storage:manage",
    "knowledge_graph:manage",
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": set(ALL_PERMISSIONS),
    "admin": set(ALL_PERMISSIONS),
    "editor": set(READ_PERMISSIONS)
    - {"models:read"}
    | {
        "generation:submit",
        "video:submit",
        "task:cancel",
        "memory:write",
        "memory:review",
        "quality:review",
        "eval:write",
        "calibration:apply",
        "models:read",
    },
    "viewer": set(READ_PERMISSIONS) - {"models:read"} | {"models:read"},
    "auditor": set(READ_PERMISSIONS)
    | {"apikey:read", "memory:review", "quality:review"},
}


def role_has_permission(role: str, permission: str | None) -> bool:
    if not permission:
        return True
    return permission in ROLE_PERMISSIONS.get(str(role or "").casefold(), set())


def required_permission(method: str, path: str) -> str | None:
    m = str(method or "GET").upper()
    p = str(path or "")
    # V4-4 policies / storage tiering / knowledge graph
    if p.startswith("/api/v1/policies"):
        if p.endswith("/validate") and m == "POST":
            return "policies:read"
        return "policies:read" if m == "GET" else "policies:manage"
    if p.startswith("/api/v1/storage/tiering"):
        return "storage:read" if m == "GET" else "storage:manage"
    if p.startswith("/api/v1/knowledge-graph"):
        return "knowledge_graph:read" if m == "GET" else "knowledge_graph:manage"
    # V4-3 compliance
    if p.startswith("/api/v1/compliance/deletion-requests"):
        return "compliance:read" if m == "GET" else "compliance:manage"
    if p.startswith("/api/v1/compliance/retention/run"):
        return "compliance:manage"
    if p.startswith("/api/v1/compliance/provenance"):
        return "compliance:read"
    if p.startswith("/api/v1/compliance/"):
        return "compliance:manage"
    # V4-2 events / webhooks / canvas sync
    if p.startswith("/api/v1/events/dlq/") and m == "POST":
        return "events:manage"
    if p.startswith("/api/v1/events/flush"):
        return "events:manage"
    if p.startswith("/api/v1/events"):
        return "events:read"
    if p.startswith("/api/v1/webhooks/subscriptions"):
        return "webhooks:read" if m == "GET" else "webhooks:manage"
    if p.startswith("/api/v1/webhooks/deliveries") and m == "POST":
        return "webhooks:manage"
    if p.startswith("/api/v1/webhooks"):
        return "webhooks:read"
    if p.startswith("/api/v1/canvas/"):
        return "task:read"
    # API keys / billing / tenants (V4-1 additive)
    if p.startswith("/api/v1/api-keys"):
        if m == "GET":
            return "apikey:read"
        return "apikey:manage"
    if p.startswith("/api/v1/tenants/") or p.startswith("/api/v1/billing/"):
        return "billing:read"
    if p.startswith("/api/v1/eval/offline-runs"):
        return "eval:read" if m == "GET" else "eval:write"
    if p.startswith("/api/v1/eval/compare") or p.startswith("/api/v1/eval/shadow"):
        return "eval:read"
    if p.startswith("/api/v1/calibration/suggestions"):
        return "calibration:read"
    if p.startswith("/api/v1/calibration/apply"):
        return "calibration:apply"
    if p.startswith("/api/v1/quality/reviews"):
        return "quality:read" if m == "GET" else "quality:review"
    if p.startswith("/api/v1/dedup/review"):
        return "memory:review"
    if p.startswith("/api/v1/memory/candidates/"):
        return "memory:write"
    if p.startswith("/api/v1/memory/revoke") or p.startswith("/api/v1/memory/feedback"):
        return "memory:write"
    if p.startswith("/api/v1/memory/search"):
        return "memory:read"
    if p.startswith("/api/v1/memory/write"):
        return "memory:write"
    if p.startswith("/api/v1/memory"):
        if m == "GET":
            return "memory:read"
        return "memory:write"
    if p.startswith("/api/v1/generation/tasks"):
        return "generation:submit"
    if p.startswith("/api/v1/upstream/"):
        return "upstream:relay"
    if p.startswith("/api/v1/decompose-tasks"):
        return "video:submit"
    if p.startswith("/api/v1/videos"):
        return "video:read" if m == "GET" else "video:submit"
    if p.startswith("/api/v1/tasks"):
        if m == "POST" and p.endswith("/cancel"):
            return "task:cancel"
        return "task:read"
    if p.startswith("/api/v1/harness/profiles"):
        return "harness:read" if m == "GET" else "harness:manage"
    if p.startswith("/api/v1/models") or p.startswith("/api/v1/quota/usage"):
        return "quota:read" if p.startswith("/api/v1/quota") else "models:read"
    if p.startswith("/api/v1/providers"):
        return "provider:read"
    if p.startswith("/api/v1/provider-callbacks"):
        return "provider:callback"
    return None


def scopes_allow(scopes: tuple[str, ...] | list[str], permission: str | None) -> bool:
    if not permission:
        return True
    if not scopes:
        return True
    allowed = {str(item) for item in scopes}
    return "*" in allowed or permission in allowed


__all__ = [
    "ALL_PERMISSIONS",
    "ROLES",
    "ROLE_PERMISSIONS",
    "READ_PERMISSIONS",
    "required_permission",
    "role_has_permission",
    "scopes_allow",
]
