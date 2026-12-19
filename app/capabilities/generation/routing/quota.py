"""Tenant / project / user quota usage tracking and enforcement (V3-2)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.ids import iso_now, new_id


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
        fallback_to_mock: bool = False,
    ) -> None:
        self.db = db
        self.enabled = bool(enabled)
        self.window_seconds = max(1, int(window_seconds or 86400))
        self.max_tokens = int(max_tokens)
        self.max_duration_ms = int(max_duration_ms)
        self.max_calls = int(max_calls)
        self.fallback_to_mock = bool(fallback_to_mock)

    def limits(self) -> dict[str, int]:
        return {
            "max_tokens": self.max_tokens,
            "max_duration_ms": self.max_duration_ms,
            "max_calls": self.max_calls,
        }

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
            "COALESCE(SUM(cost_placeholder), 0) AS cost_placeholder "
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
        }

    def _limit_violation(self, usage: dict[str, Any]) -> str | None:
        if self.max_calls >= 0 and usage["calls"] >= self.max_calls:
            return "calls"
        if self.max_tokens >= 0 and usage["tokens"] >= self.max_tokens:
            return "tokens"
        if (
            self.max_duration_ms >= 0
            and usage["duration_ms"] >= self.max_duration_ms
        ):
            return "duration_ms"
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
        tenant_usage = self._aggregate(tenant_id=tenant_id)
        dimensions["tenant"] = tenant_usage
        violation = self._limit_violation(tenant_usage)
        if violation:
            exceeded = True
            dimension, metric = "tenant", violation
        if not exceeded and project_id:
            project_usage = self._aggregate(
                tenant_id=tenant_id, project_id=project_id
            )
            dimensions["project"] = project_usage
            violation = self._limit_violation(project_usage)
            if violation:
                exceeded = True
                dimension, metric = "project", violation
        if not exceeded and user_id:
            user_usage = self._aggregate(
                tenant_id=tenant_id, user_id=user_id
            )
            dimensions["user"] = user_usage
            violation = self._limit_violation(user_usage)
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
            "limits": self.limits(),
            "usage": tenant_usage,
            "remaining": {
                "tokens": max(0, self.max_tokens - tenant_usage["tokens"])
                if self.max_tokens >= 0
                else None,
                "duration_ms": max(
                    0, self.max_duration_ms - tenant_usage["duration_ms"]
                )
                if self.max_duration_ms >= 0
                else None,
                "calls": max(0, self.max_calls - tenant_usage["calls"])
                if self.max_calls >= 0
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
        status: str = "ok",
        task_id: str | None = None,
        harness_version: str | None = None,
        canvas_id: str | None = None,
        currency: str = "USD",
    ) -> str:
        usage_id = new_id("usage")
        self.db.execute(
            """
            INSERT INTO model_usage
              (id, tenant_id, user_id, project_id, canvas_id, provider, model,
               harness_version, task_id, currency, token_count, duration_ms,
               cost_placeholder, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                status,
                iso_now(),
            ),
        )
        return usage_id


__all__ = ["QuotaService", "estimate_tokens"]
