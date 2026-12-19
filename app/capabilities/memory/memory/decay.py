"""V3 soft memory decay: explicit function plus optional auto sweep.

Default configuration (MEMORY_GATEWAY_MEMORY_DECAY_ENABLED=false) never runs
this logic. When enabled, expired TTLs, stale low-importance memories and
long-unaccessed memories are marked status=decayed (never physically deleted,
lineage is kept and the original fields remain readable).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.ids import iso_now

DEFAULT_LOW_IMPORTANCE = 0.25
DEFAULT_DECAY_TTL_DAYS = 90
MAX_DECAY_SCAN = 5000


def _parse_datetime(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def decay_reason(
    item: Any,
    *,
    now: Any = None,
    ttl_days: int = DEFAULT_DECAY_TTL_DAYS,
    low_importance: float = DEFAULT_LOW_IMPORTANCE,
) -> str | None:
    """Return a decay reason for an active memory, or None to keep it."""

    if getattr(item, "status", "active") != "active":
        return None
    current = _parse_datetime(now) if now is not None else datetime.now(timezone.utc)
    if current is None:
        return None
    ttl_at = _parse_datetime(getattr(item, "ttl_at", None))
    if ttl_at is not None and ttl_at <= current:
        return "ttl_expired"
    reference = (
        getattr(item, "last_accessed_at", None)
        or getattr(item, "updated_at", None)
        or getattr(item, "created_at", None)
    )
    reference_dt = _parse_datetime(reference)
    if reference_dt is None:
        return None
    age_days = (current - reference_dt).total_seconds() / 86400.0
    if age_days < max(1, int(ttl_days or DEFAULT_DECAY_TTL_DAYS)):
        return None
    importance = float(getattr(item, "importance", 0.5) or 0.0)
    if importance < float(low_importance):
        return "low_importance_stale"
    if int(getattr(item, "access_count", 0) or 0) == 0:
        return "unaccessed_stale"
    return None


def run_memory_decay(
    db: Any,
    store: Any,
    vector_store: Any | None = None,
    *,
    tenant_id: str | None = None,
    now: Any = None,
    ttl_days: int = DEFAULT_DECAY_TTL_DAYS,
    inactive_days: int | None = None,
    low_importance: float = DEFAULT_LOW_IMPORTANCE,
    dry_run: bool = False,
    audit: Any | None = None,
    trace_id: str = "memory-decay",
) -> dict[str, Any]:
    effective_ttl_days = int(
        inactive_days if inactive_days is not None else (ttl_days or DEFAULT_DECAY_TTL_DAYS)
    )
    effective_ttl_days = max(1, effective_ttl_days)
    timestamp = (
        _parse_datetime(now).isoformat()
        if _parse_datetime(now) is not None
        else iso_now()
    )
    conditions = ["status = 'active'"]
    params: list[Any] = []
    if tenant_id:
        conditions.append("tenant_id = ?")
        params.append(tenant_id)
    rows = db.fetchall(
        "SELECT id FROM memory_item WHERE "
        + " AND ".join(conditions)
        + " ORDER BY updated_at ASC LIMIT ?",
        [*params, MAX_DECAY_SCAN],
    )
    decayed_ids: list[str] = []
    reasons: dict[str, str] = {}
    for row in rows:
        item = store.get(row["id"])
        if item is None:
            continue
        reason = decay_reason(
            item,
            now=timestamp,
            ttl_days=effective_ttl_days,
            low_importance=low_importance,
        )
        if reason is None:
            continue
        decayed_ids.append(item.id)
        reasons[item.id] = reason
        if dry_run:
            continue
        metadata = dict(item.metadata or {})
        metadata["decay"] = {
            "reason": reason,
            "decayed_at": timestamp,
            "previous_status": item.status,
            "ttl_days": effective_ttl_days,
            "low_importance_threshold": float(low_importance),
            "soft_delete": True,
        }
        store.update(
            item.id,
            status="decayed",
            metadata=metadata,
            updated_at=timestamp,
        )
        if vector_store is not None:
            try:
                vector_store.delete(item.id)
            except Exception:
                pass
    result = {
        "enabled": True,
        "scanned": len(rows),
        "decayed": len(decayed_ids),
        "memory_ids": decayed_ids,
        "reasons": reasons,
        "ttl_days": effective_ttl_days,
        "inactive_days": effective_ttl_days,
        "low_importance_threshold": float(low_importance),
        "soft_delete": True,
        "dry_run": bool(dry_run),
    }
    if audit is not None and decayed_ids and not dry_run:
        try:
            audit.log(
                "memory.decay",
                tenant_id=tenant_id or "all",
                user_id="memory-decay",
                trace_id=trace_id,
                resource_type="memory",
                resource_id=None,
                status="ok",
                detail={
                    "decayed": len(decayed_ids),
                    "memory_ids": decayed_ids[:50],
                    "reasons": reasons,
                    "ttl_days": effective_ttl_days,
                    "soft_delete": True,
                },
            )
        except Exception:
            pass
    return result


apply_memory_decay = run_memory_decay


__all__ = [
    "DEFAULT_DECAY_TTL_DAYS",
    "DEFAULT_LOW_IMPORTANCE",
    "apply_memory_decay",
    "decay_reason",
    "run_memory_decay",
]
