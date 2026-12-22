"""Tenant / project / user quota usage tracking and enforcement (V3-2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.errors import GatewayError
from app.domain.ids import iso_now, new_id, utc_now


def estimate_tokens(usage: Any, prompt: str = "") -> int:
    """Read provider usage tokens or use a deterministic placeholder estimate."""

    if isinstance(usage, dict):
        for key in ("total_tokens", "tokens"):
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return max(0, int(value))
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        if isinstance(prompt_tokens, (int, float)) or isinstance(
            completion_tokens, (int, float)
        ):
            return max(
                0,
                int(prompt_tokens or 0) + int(completion_tokens or 0),
            )
    # Placeholder: roughly four characters per token.
    return max(1, len(prompt or "") // 4)


class QuotaService:
    """Queries the local model_usage table and enforces configured limits."""

    def __init__(
        self,
        db: Any,
        *,
        enabled: bool = False,
        window_seconds: int = 86400,
        max_tokens: int = 1_000_000,
        max_duration_ms: int = 3_600_000,
        max_calls: int = 10_000,
        max_cost_amount: float = -1.0,
        fallback_to_mock: bool = False,
        audit: Any | None = None,
    ) -> None:
        self.db = db
        self.enabled = bool(enabled)
        self.window_seconds = max(1, int(window_seconds or 86400))
        self.max_tokens = int(max_tokens)
        self.max_duration_ms = int(max_duration_ms)
        self.max_calls = int(max_calls)
        self.max_cost_amount = float(max_cost_amount)
        self.fallback_to_mock = bool(fallback_to_mock)
        self.audit = audit

    def limits(self) -> dict[str, int]:
        return {
            "max_tokens": self.max_tokens,
            "max_duration_ms": self.max_duration_ms,
            "max_calls": self.max_calls,
            "max_cost_amount": self.max_cost_amount,
        }


    def _limit_id(self, tenant_id: str, project_id: str | None) -> str:
        return f"{tenant_id}:{project_id or ''}"

    def limits_for(
        self, tenant_id: str, project_id: str | None = None
    ) -> dict[str, int]:
        base = self.limits()
        try:
            row = self.db.fetchone(
                "SELECT * FROM quota_limit WHERE id = ?",
                (self._limit_id(tenant_id, project_id),),
            )
        except Exception:
            row = None
        if row is not None:
            for key in ("max_calls", "max_tokens", "max_duration_ms"):
                if row.get(key) is not None:
                    base[key] = int(row[key])
            if row.get("max_cost_amount") is not None:
                base["max_cost_amount"] = float(row["max_cost_amount"])
        return base

    def set_limits(
        self,
        *,
        tenant_id: str,
        project_id: str | None = None,
        max_calls: int | None = None,
        max_tokens: int | None = None,
        max_duration_ms: int | None = None,
        max_cost_amount: float | None = None,
    ) -> dict[str, Any]:
        current = self.limits_for(tenant_id, project_id)
        limit_id = self._limit_id(tenant_id, project_id)
        now = iso_now()
        self.db.execute(
            "INSERT OR REPLACE INTO quota_limit "
            "(id, tenant_id, project_id, max_calls, max_tokens, max_duration_ms, max_cost_amount, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                limit_id,
                tenant_id,
                project_id or "",
                int(max_calls) if max_calls is not None else current["max_calls"],
                int(max_tokens) if max_tokens is not None else current["max_tokens"],
                int(max_duration_ms) if max_duration_ms is not None else current["max_duration_ms"],
                float(max_cost_amount) if max_cost_amount is not None else float(current.get("max_cost_amount", -1.0)),
                now,
            ),
        )
        if self.audit is not None:
            try:
                self.audit.log(
                    "quota.limits.updated",
                    tenant_id=tenant_id,
                    user_id="quota-admin",
                    trace_id="quota-limits",
                    resource_type="quota_limit",
                    resource_id=limit_id,
                    detail={
                        "project_id": project_id,
                        "limits": self.limits_for(tenant_id, project_id),
                    },
                )
            except Exception:
                pass
        return {
            "id": limit_id,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "limits": self.limits_for(tenant_id, project_id),
            "max_cost_amount": float(current.get("max_cost_amount", -1.0)) if max_cost_amount is None else float(max_cost_amount),
            "updated_at": now,
        }

    def _reserved_aggregate(
        self, *, tenant_id: str, project_id: str | None = None, user_id: str | None = None
    ) -> dict[str, Any]:
        sql = (
            "SELECT COUNT(*) AS calls, COALESCE(SUM(tokens), 0) AS tokens, "
            "COALESCE(SUM(duration_ms), 0) AS duration_ms, "
            "COALESCE(SUM(cost_amount), 0) AS cost_amount "
            "FROM quota_reservation WHERE tenant_id = ? AND status = 'reserved' AND expires_at > ?"
        )
        params: list[Any] = [tenant_id, iso_now()]
        if project_id is not None:
            sql += " AND project_id = ?"
            params.append(project_id)
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        try:
            row = self.db.fetchone(sql, params) or {}
        except Exception:
            row = {}
        return {
            "calls": int(row.get("calls") or 0),
            "tokens": int(row.get("tokens") or 0),
            "duration_ms": int(row.get("duration_ms") or 0),
            "cost_amount": round(float(row.get("cost_amount") or 0.0), 6),
        }

    def _effective_usage(
        self, *, tenant_id: str, project_id: str | None = None, user_id: str | None = None
    ) -> dict[str, Any]:
        actual = self._aggregate(tenant_id=tenant_id, project_id=project_id, user_id=user_id)
        reserved = self._reserved_aggregate(tenant_id=tenant_id, project_id=project_id, user_id=user_id)
        return {
            "calls": actual["calls"] + reserved["calls"],
            "tokens": actual["tokens"] + reserved["tokens"],
            "duration_ms": actual["duration_ms"] + reserved["duration_ms"],
            "cost_placeholder": actual["cost_placeholder"],
            "cost_amount": round(actual["cost_amount"] + reserved["cost_amount"], 6),
            "reserved": reserved,
        }

    def reserve(
        self,
        *,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        task_id: str | None = None,
        calls: int = 1,
        tokens: int = 0,
        duration_ms: int = 0,
        cost_amount: float = 0.0,
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        transaction = getattr(self.db, "transaction", None)
        if callable(transaction):
            with transaction():
                return self._reserve_locked(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    project_id=project_id,
                    task_id=task_id,
                    calls=calls,
                    tokens=tokens,
                    duration_ms=duration_ms,
                    cost_amount=cost_amount,
                    ttl_seconds=ttl_seconds,
                )
        return self._reserve_locked(
            tenant_id=tenant_id,
            user_id=user_id,
            project_id=project_id,
            task_id=task_id,
            calls=calls,
            tokens=tokens,
            duration_ms=duration_ms,
            cost_amount=cost_amount,
            ttl_seconds=ttl_seconds,
        )

    def _reserve_locked(
        self,
        *,
        tenant_id: str,
        user_id: str,
        project_id: str | None,
        task_id: str | None,
        calls: int,
        tokens: int,
        duration_ms: int,
        cost_amount: float,
        ttl_seconds: int,
    ) -> dict[str, Any]:
        state = self.check(
            tenant_id=tenant_id, project_id=project_id, user_id=user_id
        )
        if state.get("enabled") and state.get("exceeded"):
            raise GatewayError(
                "quota exceeded",
                code="quota_exceeded",
                status_code=429,
                details={"quota_state": state},
            )
        now = iso_now()
        expires = (
            utc_now() + timedelta(seconds=max(30, int(ttl_seconds or 600)))
        ).isoformat(timespec="milliseconds")
        reservation_id = new_id("qres")
        self.db.execute(
            "INSERT INTO quota_reservation "
            "(id, tenant_id, user_id, project_id, task_id, calls, tokens, duration_ms, "
            " cost_amount, status, expires_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)",
            (
                reservation_id,
                tenant_id,
                user_id,
                project_id,
                task_id,
                max(1, int(calls or 1)),
                max(0, int(tokens or 0)),
                max(0, int(duration_ms or 0)),
                max(0.0, float(cost_amount or 0.0)),
                expires,
                now,
                now,
            ),
        )
        return {
            "id": reservation_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "project_id": project_id,
            "task_id": task_id,
            "calls": max(1, int(calls or 1)),
            "tokens": max(0, int(tokens or 0)),
            "duration_ms": max(0, int(duration_ms or 0)),
            "cost_amount": max(0.0, float(cost_amount or 0.0)),
            "status": "reserved",
            "expires_at": expires,
        }

    def release(self, reservation_id: str) -> bool:
        now = iso_now()
        row = self.db.fetchone(
            "UPDATE quota_reservation SET status = 'released', updated_at = ? "
            "WHERE id = ? AND status = 'reserved' RETURNING id",
            (now, reservation_id),
        )
        return row is not None

    def settle(
        self,
        reservation_id: str,
        *,
        tokens: int = 0,
        duration_ms: int = 0,
        cost_amount: float = 0.0,
        provider: str = "",
        model: str = "",
        task_id: str | None = None,
        harness_version: str | None = None,
        canvas_id: str | None = None,
        currency: str = "CNY",
        status: str = "ok",
    ) -> str | None:
        transaction = getattr(self.db, "transaction", None)
        if callable(transaction):
            with transaction():
                return self._settle_locked(
                    reservation_id,
                    tokens=tokens,
                    duration_ms=duration_ms,
                    cost_amount=cost_amount,
                    provider=provider,
                    model=model,
                    task_id=task_id,
                    harness_version=harness_version,
                    canvas_id=canvas_id,
                    currency=currency,
                    status=status,
                )
        return self._settle_locked(
            reservation_id,
            tokens=tokens,
            duration_ms=duration_ms,
            cost_amount=cost_amount,
            provider=provider,
            model=model,
            task_id=task_id,
            harness_version=harness_version,
            canvas_id=canvas_id,
            currency=currency,
            status=status,
        )

    def _settle_locked(
        self,
        reservation_id: str,
        *,
        tokens: int,
        duration_ms: int,
        cost_amount: float,
        provider: str,
        model: str,
        task_id: str | None,
        harness_version: str | None,
        canvas_id: str | None,
        currency: str,
        status: str,
    ) -> str | None:
        reservation = self.db.fetchone(
            "SELECT * FROM quota_reservation WHERE id = ?", (reservation_id,)
        )
        if reservation is None or str(reservation.get("status")) != "reserved":
            return None
        updated = self.db.fetchone(
            "UPDATE quota_reservation SET status = 'settled', tokens = ?, duration_ms = ?, "
            "cost_amount = ?, updated_at = ? WHERE id = ? AND status = 'reserved' RETURNING id",
            (
                max(0, int(tokens or 0)),
                max(0, int(duration_ms or 0)),
                max(0.0, float(cost_amount or 0.0)),
                iso_now(),
                reservation_id,
            ),
        )
        if updated is None:
            return None
        return self.record(
            tenant_id=str(reservation["tenant_id"]),
            user_id=str(reservation["user_id"]),
            project_id=reservation.get("project_id"),
            provider=provider,
            model=model,
            tokens=tokens,
            duration_ms=duration_ms,
            cost_amount=cost_amount,
            status=status,
            task_id=task_id or reservation.get("task_id"),
            harness_version=harness_version,
            canvas_id=canvas_id,
            currency=currency,
        )

    def _cutoff(self) -> str:
        return (
            datetime.now(timezone.utc) - timedelta(seconds=self.window_seconds)
        ).isoformat()

    def _aggregate(
        self,
        *,
        tenant_id: str,
        project_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        sql = (
            "SELECT COUNT(*) AS calls, "
            "COALESCE(SUM(token_count), 0) AS tokens, "
            "COALESCE(SUM(duration_ms), 0) AS duration_ms, "
            "COALESCE(SUM(cost_placeholder), 0) AS cost_placeholder, "
            "COALESCE(SUM(cost_amount), 0) AS cost_amount "
            "FROM model_usage WHERE tenant_id = ? AND created_at >= ?"
        )
        params: list[Any] = [tenant_id, self._cutoff()]
        if project_id is not None:
            sql += " AND project_id = ?"
            params.append(project_id)
        if user_id is not None:
            sql += " AND user_id = ?"
            params.append(user_id)
        try:
            row = self.db.fetchone(sql, params) or {}
        except Exception:
            row = {}
        return {
            "calls": int(row.get("calls") or 0),
            "tokens": int(row.get("tokens") or 0),
            "duration_ms": int(row.get("duration_ms") or 0),
            "cost_placeholder": round(
                float(row.get("cost_placeholder") or 0.0), 6
            ),
            "cost_amount": round(float(row.get("cost_amount") or 0.0), 6),
        }

    def _limit_violation(
        self, usage: dict[str, Any], limits: dict[str, int] | None = None
    ) -> str | None:
        effective = limits or self.limits()
        if effective["max_calls"] >= 0 and usage["calls"] >= effective["max_calls"]:
            return "calls"
        if effective["max_tokens"] >= 0 and usage["tokens"] >= effective["max_tokens"]:
            return "tokens"
        if (
            effective["max_duration_ms"] >= 0
            and usage["duration_ms"] >= effective["max_duration_ms"]
        ):
            return "duration_ms"
        max_cost = float(effective.get("max_cost_amount", -1.0))
        if max_cost >= 0 and float(usage.get("cost_amount") or 0.0) >= max_cost:
            return "cost_amount"
        return None

    def check(
        self,
        *,
        tenant_id: str,
        project_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        dimensions: dict[str, dict[str, Any]] = {}
        exceeded = False
        dimension: str | None = None
        metric: str | None = None
        tenant_limits = self.limits_for(tenant_id)
        tenant_usage = self._effective_usage(tenant_id=tenant_id)
        dimensions["tenant"] = tenant_usage
        violation = self._limit_violation(tenant_usage, tenant_limits)
        if violation:
            exceeded = True
            dimension, metric = "tenant", violation
        if not exceeded and project_id:
            project_limits = self.limits_for(tenant_id, project_id)
            project_usage = self._effective_usage(
                tenant_id=tenant_id, project_id=project_id
            )
            dimensions["project"] = project_usage
            violation = self._limit_violation(project_usage, project_limits)
            if violation:
                exceeded = True
                dimension, metric = "project", violation
        if not exceeded and user_id:
            user_usage = self._effective_usage(
                tenant_id=tenant_id, user_id=user_id
            )
            dimensions["user"] = user_usage
            violation = self._limit_violation(user_usage, tenant_limits)
            if violation:
                exceeded = True
                dimension, metric = "user", violation
        enforced = bool(self.enabled and exceeded)
        reason = (
            f"quota_exceeded:{dimension}:{metric}"
            if exceeded and dimension and metric
            else None
        )
        return {
            "enabled": self.enabled,
            "enforced": enforced,
            "exceeded": exceeded,
            "dimension": dimension,
            "metric": metric,
            "reason": reason,
            "window_seconds": self.window_seconds,
            "limits": tenant_limits,
            "usage": tenant_usage,
            "remaining": {
                "tokens": max(0, tenant_limits["max_tokens"] - tenant_usage["tokens"])
                if tenant_limits["max_tokens"] >= 0
                else None,
                "duration_ms": max(
                    0, tenant_limits["max_duration_ms"] - tenant_usage["duration_ms"]
                )
                if tenant_limits["max_duration_ms"] >= 0
                else None,
                "calls": max(0, tenant_limits["max_calls"] - tenant_usage["calls"])
                if tenant_limits["max_calls"] >= 0
                else None,
                "cost_amount": max(
                    0.0,
                    float(tenant_limits.get("max_cost_amount", -1.0))
                    - tenant_usage["cost_amount"],
                )
                if float(tenant_limits.get("max_cost_amount", -1.0)) >= 0
                else None,
            },
            "dimensions": dimensions,
            "fallback_to_mock": self.fallback_to_mock,
        }

    def usage(
        self,
        *,
        tenant_id: str,
        project_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        state = self.check(
            tenant_id=tenant_id, project_id=project_id, user_id=user_id
        )
        return state

    def record(
        self,
        *,
        tenant_id: str,
        user_id: str,
        project_id: str | None = None,
        provider: str = "",
        model: str = "",
        tokens: int = 0,
        duration_ms: int = 0,
        cost_placeholder: float = 0.0,
        cost_amount: float | None = None,
        status: str = "ok",
        task_id: str | None = None,
        harness_version: str | None = None,
        canvas_id: str | None = None,
        currency: str = "USD",
    ) -> str:
        usage_id = new_id("usage")
        actual_cost = (
            float(cost_placeholder or 0.0)
            if cost_amount is None
            else float(cost_amount or 0.0)
        )
        self.db.execute(
            """
            INSERT INTO model_usage
              (id, tenant_id, user_id, project_id, canvas_id, provider, model,
               harness_version, task_id, currency, token_count, duration_ms,
               cost_placeholder, cost_amount, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usage_id,
                tenant_id,
                user_id,
                project_id,
                canvas_id,
                provider,
                model,
                harness_version,
                task_id,
                currency or "USD",
                max(0, int(tokens or 0)),
                max(0, int(duration_ms or 0)),
                round(float(cost_placeholder or 0.0), 6),
                round(actual_cost, 6),
                status,
                iso_now(),
            ),
        )
        return usage_id

    def ledger(
        self,
        *,
        tenant_id: str,
        task_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        conditions = ["tenant_id = ?"]
        params: list[Any] = [tenant_id]
        if task_id:
            conditions.append("task_id = ?")
            params.append(task_id)
        rows = self.db.fetchall(
            "SELECT id, task_id, provider, model, token_count, duration_ms, "
            "cost_amount, currency, status, created_at "
            "FROM model_usage WHERE "
            + " AND ".join(conditions)
            + " ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, min(int(limit or 100), 500))],
        )
        items = [
            {
                **row,
                "cost": round(float(row.get("cost_amount") or 0.0), 6),
            }
            for row in rows
        ]
        return {
            "tenant_id": tenant_id,
            "task_id": task_id,
            "count": len(items),
            "total_cost": round(sum(item["cost"] for item in items), 6),
            "items": items,
        }


__all__ = ["QuotaService", "estimate_tokens"]
