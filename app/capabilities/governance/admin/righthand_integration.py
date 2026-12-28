"""Read-only aggregation for the Heart admin RightHand integration self-check."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.ids import utc_now

TOP_ERROR_WINDOW_HOURS = 24
TOP_ERROR_LIMIT = 5
_HTTP_STATUS_RE = re.compile(r"HTTP\s+status\s+(\d{3})", re.IGNORECASE)


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _timestamp(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _duration_ms(started_at: Any, finished_at: Any) -> int | None:
    started = _timestamp(started_at)
    finished = _timestamp(finished_at)
    if started is None or finished is None:
        return None
    elapsed = (finished - started).total_seconds() * 1000
    if elapsed < 0:
        return None
    return int(round(elapsed))


def service_token_fingerprint(service_token: Any) -> str | None:
    token = str(service_token or "").strip()
    if not token:
        return None
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def parse_allowed_tenants(value: Any) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _consumer(settings: Any) -> dict[str, Any]:
    token = str(getattr(settings, "service_token", None) or "").strip()
    return {
        "name": "RightHand",
        "service_token_configured": bool(token),
        "service_token_fingerprint": service_token_fingerprint(token),
        "allowed_tenants": parse_allowed_tenants(
            getattr(settings, "service_token_allowed_tenants", "")
        ),
        "default_tenant": getattr(settings, "default_tenant_id", None),
        "auth_enabled": bool(getattr(settings, "auth_enabled", False)),
    }


def _health_check(container: Any) -> dict[str, Any]:
    try:
        backends = {
            name: status.as_dict() for name, status in container.backend_status.all().items()
        }
    except Exception as exc:
        return {
            "key": "health",
            "ok": False,
            "value": "unavailable",
            "details": {"error": type(exc).__name__},
        }
    degraded = any(bool(item.get("degraded")) for item in backends.values())
    return {
        "key": "health",
        "ok": not degraded,
        "value": "degraded" if degraded else "ok",
        "details": {"degraded": degraded, "backends": backends},
    }


def _registry_check(container: Any) -> dict[str, Any]:
    try:
        registry = container.model_registry
        models = list(registry.models)
        degraded = bool(registry.degraded)
        details = {
            "count": len(models),
            "version": registry.version,
            "source": registry.source,
            "degraded": degraded,
            "degradation_reason": registry.degradation_reason,
        }
    except Exception as exc:
        return {
            "key": "registry",
            "ok": False,
            "value": None,
            "details": {"error": type(exc).__name__},
        }
    return {
        "key": "registry",
        "ok": details["count"] > 0 and not degraded,
        "value": details,
        "details": details,
    }


def _checks(container: Any) -> list[dict[str, Any]]:
    settings = container.settings
    task_engine = str(getattr(settings, "task_engine", "") or "").strip()
    timeout_ms = int(getattr(settings, "task_timeout_ms", 0) or 0)
    poll_timeout_ms = int(getattr(settings, "tokenhub_poll_timeout_ms", 0) or 0)
    allowed_tenants = parse_allowed_tenants(
        getattr(settings, "service_token_allowed_tenants", "")
    )
    default_tenant = str(getattr(settings, "default_tenant_id", "") or "").strip()
    token_configured = bool(str(getattr(settings, "service_token", None) or "").strip())
    scheduler_enabled = bool(getattr(settings, "scheduler_enabled", False))
    return [
        _health_check(container),
        {
            "key": "auth_enabled",
            "ok": bool(getattr(settings, "auth_enabled", False)),
            "value": bool(getattr(settings, "auth_enabled", False)),
            "details": {"required": True},
        },
        {
            "key": "service_token_configured",
            "ok": token_configured,
            "value": "configured" if token_configured else "missing",
            "details": {"fingerprint": service_token_fingerprint(
                getattr(settings, "service_token", None)
            )},
        },
        {
            "key": "default_tenant",
            "ok": default_tenant.casefold() == "right-hand",
            "value": default_tenant or None,
            "details": {"expected": "right-hand"},
        },
        {
            "key": "allowed_tenants",
            "ok": "right-hand" in {item.casefold() for item in allowed_tenants},
            "value": allowed_tenants,
            "details": {"expected_includes": "right-hand"},
        },
        {
            "key": "task_engine",
            "ok": task_engine.casefold() == "durable",
            "value": task_engine or None,
            "details": {"expected": "durable"},
        },
        {
            "key": "scheduler_enabled",
            "ok": scheduler_enabled,
            "value": scheduler_enabled,
            "details": {"expected": True},
        },
        {
            "key": "task_timeout_ms",
            "ok": timeout_ms > 0 and timeout_ms > poll_timeout_ms,
            "value": timeout_ms,
            "details": {
                "tokenhub_poll_timeout_ms": poll_timeout_ms,
                "expected": "task_timeout_ms > tokenhub_poll_timeout_ms",
                "covers_poll_timeout": timeout_ms > poll_timeout_ms,
            },
        },
        _registry_check(container),
    ]


def _queue(container: Any) -> dict[str, Any]:
    try:
        rows = container.db.fetchall(
            "SELECT state, COUNT(*) AS n FROM task_queue_job GROUP BY state"
        )
    except Exception as exc:
        return {
            "available": False,
            "queued": None,
            "running": None,
            "polling": None,
            "state_counts": {},
            "total": None,
            "error": type(exc).__name__,
        }
    state_counts: dict[str, int] = {}
    for row in rows:
        state = str(row.get("state") or "unknown")
        state_counts[state] = int(row.get("n") or 0)
    return {
        "available": True,
        "queued": int(state_counts.get("queued", 0)),
        "running": int(state_counts.get("leased", 0)),
        "polling": int(state_counts.get("polling", 0)),
        "state_counts": dict(sorted(state_counts.items())),
        "total": sum(state_counts.values()),
        "state_mapping": {"queued": "queued", "running": "leased", "polling": "polling"},
    }


def _error_code(output: dict[str, Any], error_text: Any) -> str | None:
    for key in ("error", "failure_detail"):
        node = output.get(key)
        if not isinstance(node, dict):
            continue
        inner = node.get("error") if isinstance(node.get("error"), dict) else node
        code = inner.get("code")
        if isinstance(code, str) and code.strip():
            return code.strip()
    match = _HTTP_STATUS_RE.search(str(error_text or ""))
    if match:
        return f"http_{match.group(1)}"
    return None


def _route_parts(row: dict[str, Any], routing: dict[str, Any]) -> tuple[str | None, str | None]:
    provider = routing.get("route_target_provider") or routing.get("selected_provider")
    model = routing.get("route_target_model") or routing.get("selected_model")
    if not provider or not model:
        attempts = routing.get("attempts")
        if isinstance(attempts, list) and attempts and isinstance(attempts[0], dict):
            provider = provider or attempts[0].get("provider")
            model = model or attempts[0].get("model")
    provider = provider or row.get("provider")
    model = model or row.get("model_version")
    provider_text = str(provider).strip() if provider else ""
    model_text = str(model).strip() if model else ""
    route_key = f"{provider_text}:{model_text}" if provider_text and model_text else None
    return route_key, model_text or None


def _recent_calls(container: Any, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    try:
        rows = container.db.fetchall(
            "SELECT t.id AS task_id, t.status AS status, t.error AS error, "
            "t.output_json AS output_json, t.created_at AS created_at, "
            "t.started_at AS started_at, t.finished_at AS finished_at, "
            "g.routing_json AS routing_json, g.model_version AS model_version, "
            "g.provider AS provider "
            "FROM task_run t LEFT JOIN generation_task g ON g.task_id = t.id "
            "ORDER BY t.created_at DESC, t.id DESC LIMIT ?",
            (limit,),
        )
    except Exception as exc:
        return [], type(exc).__name__
    task_ids = [str(row.get("task_id")) for row in rows if row.get("task_id")]
    trace_by_task: dict[str, str] = {}
    if task_ids:
        placeholders = ",".join("?" for _ in task_ids)
        try:
            trace_rows = container.db.fetchall(
                "SELECT resource_id, trace_id, MAX(created_at) AS latest FROM audit_log "
                f"WHERE resource_id IN ({placeholders}) AND trace_id IS NOT NULL "
                "GROUP BY resource_id",
                tuple(task_ids),
            )
            trace_by_task = {
                str(item.get("resource_id")): str(item.get("trace_id"))
                for item in trace_rows
                if item.get("trace_id")
            }
        except Exception:
            trace_by_task = {}
    calls: list[dict[str, Any]] = []
    for row in rows:
        output = _json_object(row.get("output_json"))
        routing = _json_object(row.get("routing_json"))
        task_id = str(row.get("task_id") or "") or None
        route_key, model = _route_parts(row, routing)
        trace_id = output.get("trace_id") or (trace_by_task.get(task_id) if task_id else None)
        calls.append({
            "time": row.get("created_at"),
            "trace_id": str(trace_id) if trace_id else None,
            "task_id": task_id,
            "route_key": route_key,
            "model": model,
            "status": row.get("status"),
            "duration_ms": _duration_ms(row.get("started_at"), row.get("finished_at")),
            "error_code": _error_code(output, row.get("error")),
            "error_message": str(row.get("error")) if row.get("error") else None,
        })
    return calls, None


def _top_errors(container: Any, *, since: datetime) -> tuple[list[dict[str, Any]], str | None]:
    try:
        rows = container.db.fetchall(
            "SELECT status, error, output_json, created_at FROM task_run "
            "WHERE created_at >= ? ORDER BY created_at DESC",
            (since.isoformat(timespec="milliseconds"),),
        )
    except Exception as exc:
        return [], type(exc).__name__
    counts: Counter[str] = Counter()
    last_seen: dict[str, str] = {}
    for row in rows:
        code = _error_code(_json_object(row.get("output_json")), row.get("error"))
        if not code:
            continue
        counts[code] += 1
        last_seen.setdefault(code, str(row.get("created_at") or ""))
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:TOP_ERROR_LIMIT]
    return [
        {"error_code": code, "count": count, "last_seen": last_seen.get(code) or None}
        for code, count in ordered
    ], None


def build_righthand_integration_snapshot(container: Any, *, limit: int) -> dict[str, Any]:
    settings = container.settings
    now = utc_now()
    since = now - timedelta(hours=TOP_ERROR_WINDOW_HOURS)
    calls, calls_error = _recent_calls(container, limit)
    top_errors, errors_error = _top_errors(container, since=since)
    queue = _queue(container)
    return {
        "generated_at": now.isoformat(timespec="milliseconds"),
        "read_only": True,
        "consumer": _consumer(settings),
        "checks": _checks(container),
        "queue": queue,
        "recent_calls": calls,
        "recent_calls_limit": limit,
        "top_errors": top_errors,
        "top_errors_window": {
            "hours": TOP_ERROR_WINDOW_HOURS,
            "since": since.isoformat(timespec="milliseconds"),
            "limit": TOP_ERROR_LIMIT,
            "available": errors_error is None,
        },
        "data_status": {
            "queue_available": bool(queue.get("available")),
            "recent_calls_available": calls_error is None,
            "top_errors_available": errors_error is None,
            "recent_calls_error": calls_error,
            "top_errors_error": errors_error,
        },
    }


__all__ = [
    "build_righthand_integration_snapshot",
    "parse_allowed_tenants",
    "service_token_fingerprint",
]
