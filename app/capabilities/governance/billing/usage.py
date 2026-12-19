"""V4-1 usage/billing/cost attribution reporting over model_usage."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from app.domain.errors import ValidationError


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _window_start(window: str) -> datetime | None:
    now = _now()
    value = str(window or "all").strip().casefold()
    if value == "day":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if value == "month":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return None


class UsageBillingService:
    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        quota_service: Any | None = None,
        audit: Any | None = None,
        metrics: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.quota_service = quota_service
        self.audit = audit
        self.metrics = metrics
        self.price_table_info = self._load_price_table(
            getattr(settings, "billing_price_table_path", None)
        )

    def _load_price_table(self, path: str | None) -> dict[str, Any]:
        info: dict[str, Any] = {
            "source": "default",
            "path": path,
            "degraded": False,
            "degradation_reason": None,
            "currency": getattr(self.settings, "billing_currency", "USD"),
            "models": {},
            "default": {},
        }
        if not path:
            return info
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                raise ValueError("price_table_invalid")
            models = raw.get("models")
            if isinstance(models, list):
                models_map = {
                    f"{item.get('provider', '')}/{item.get('model', '')}": item
                    for item in models
                    if isinstance(item, Mapping)
                }
            elif isinstance(models, Mapping):
                models_map = dict(models)
            else:
                models_map = {}
            info["source"] = "file"
            info["models"] = models_map
            default = raw.get("default")
            info["default"] = dict(default) if isinstance(default, Mapping) else {}
            if raw.get("currency"):
                info["currency"] = str(raw.get("currency"))
        except Exception as exc:
            info["source"] = "fallback"
            info["degraded"] = True
            info["degradation_reason"] = (
                f"price_table_fallback:default:{type(exc).__name__}"
            )
        return info

    def _prices_for(self, provider: str | None, model: str | None) -> dict[str, float]:
        models = self.price_table_info.get("models") or {}
        provider = str(provider or "")
        model = str(model or "")
        entry = None
        for key in (f"{provider}/{model}", model, provider):
            if key in models:
                entry = models[key]
                break
        if not isinstance(entry, Mapping):
            entry = self.price_table_info.get("default") or {}
        prices: dict[str, float] = {}
        for key in ("per_1k_tokens", "per_call", "per_second"):
            try:
                prices[key] = float(entry.get(key, 0.0) or 0.0)
            except (TypeError, ValueError):
                prices[key] = 0.0
        return prices

    @staticmethod
    def _row_cost(row: Mapping[str, Any]) -> float:
        try:
            return float(row.get("cost_placeholder") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _priced_cost(self, row: Mapping[str, Any]) -> float:
        cost = self._row_cost(row)
        prices = self._prices_for(row.get("provider"), row.get("model"))
        try:
            tokens = float(row.get("token_count") or 0)
            duration_ms = float(row.get("duration_ms") or 0)
        except (TypeError, ValueError):
            tokens = 0.0
            duration_ms = 0.0
        cost += (
            tokens / 1000.0 * prices.get("per_1k_tokens", 0.0)
            + prices.get("per_call", 0.0)
            + duration_ms / 1000.0 * prices.get("per_second", 0.0)
        )
        return round(cost, 6)

    def _rows(
        self,
        *,
        tenant_id: str | None = None,
        project_id: str | None = None,
        user_id: str | None = None,
        window: str = "all",
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            conditions.append("tenant_id = ?")
            params.append(tenant_id)
        if project_id is not None:
            conditions.append("project_id = ?")
            params.append(project_id)
        if user_id is not None:
            conditions.append("user_id = ?")
            params.append(user_id)
        start = since or _window_start(window)
        if start is not None:
            conditions.append("created_at >= ?")
            params.append(start.isoformat())
        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        rows = self.db.fetchall(
            "SELECT * FROM model_usage" + where + " ORDER BY created_at ASC",
            params,
        )
        return [dict(row) for row in rows]

    def _aggregate(self, rows: list[Mapping[str, Any]]) -> dict[str, Any]:
        calls = len(rows)
        tokens = sum(int(row.get("token_count") or 0) for row in rows)
        duration_ms = sum(int(row.get("duration_ms") or 0) for row in rows)
        cost = sum(self._row_cost(row) for row in rows)
        priced = sum(self._priced_cost(row) for row in rows)
        return {
            "calls": calls,
            "tokens": tokens,
            "duration_ms": duration_ms,
            "cost_placeholder": round(cost, 6),
            "priced_cost_placeholder": round(priced, 6),
            "currency": self.price_table_info.get("currency")
            or getattr(self.settings, "billing_currency", "USD"),
        }

    def _storage_summary(self, tenant_id: str) -> dict[str, Any]:
        try:
            artifacts = self.db.fetchone(
                "SELECT COUNT(*) AS count, COALESCE(SUM(size_bytes), 0) AS bytes "
                "FROM artifact WHERE tenant_id = ?",
                (tenant_id,),
            ) or {}
            memories = self.db.fetchone(
                "SELECT COUNT(*) AS count FROM memory_item WHERE tenant_id = ?",
                (tenant_id,),
            ) or {}
        except Exception:
            artifacts, memories = {}, {}
        artifact_count = int(artifacts.get("count") or 0)
        memory_count = int(memories.get("count") or 0)
        return {
            "artifacts_count": artifact_count,
            "artifact_bytes": int(artifacts.get("bytes") or 0),
            "memory_items_count": memory_count,
            "objects_count": artifact_count + memory_count,
            "storage_placeholder": int(artifacts.get("bytes") or 0),
        }

    def usage(
        self,
        tenant_id: str,
        *,
        project_id: str | None = None,
        user_id: str | None = None,
        window: str = "all",
    ) -> dict[str, Any]:
        # One unfiltered read lets us compute all three windows consistently.
        all_rows = self._rows(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
        )
        windows: dict[str, dict[str, Any]] = {}
        for name in ("day", "month", "all"):
            start = _window_start(name)
            subset = (
                all_rows
                if start is None
                else [
                    row
                    for row in all_rows
                    if str(row.get("created_at") or "") >= start.isoformat()
                ]
            )
            windows[name] = self._aggregate(subset)
        selected = windows.get(str(window or "all").casefold(), windows["all"])
        limits = (
            self.quota_service.limits()
            if self.quota_service is not None
            else {"max_tokens": None, "max_duration_ms": None, "max_calls": None}
        )
        remaining = {}
        for name in ("day", "month", "all"):
            entry = windows[name]
            call_limit = limits.get("max_calls")
            token_limit = limits.get("max_tokens")
            duration_limit = limits.get("max_duration_ms")
            remaining[name] = {
                "calls": max(0, int(call_limit) - entry["calls"])
                if call_limit is not None and int(call_limit) >= 0
                else None,
                "tokens": max(0, int(token_limit) - entry["tokens"])
                if token_limit is not None and int(token_limit) >= 0
                else None,
                "duration_ms": max(0, int(duration_limit) - entry["duration_ms"])
                if duration_limit is not None and int(duration_limit) >= 0
                else None,
            }
        quota_state = None
        if self.quota_service is not None:
            try:
                quota_state = self.quota_service.check(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    user_id=user_id,
                )
            except Exception:
                quota_state = None
        return {
            "tenant_id": tenant_id,
            "project_id": project_id,
            "user_id": user_id,
            "window": window,
            "usage": selected,
            "windows": windows,
            "remaining": remaining,
            "limits": limits,
            "quota": quota_state,
            "storage": self._storage_summary(tenant_id),
            "currency": self.price_table_info.get("currency")
            or getattr(self.settings, "billing_currency", "USD"),
        }

    def billing_summary(
        self,
        tenant_id: str,
        *,
        project_id: str | None = None,
        user_id: str | None = None,
        window: str = "month",
    ) -> dict[str, Any]:
        usage = self.usage(
            tenant_id,
            project_id=project_id,
            user_id=user_id,
            window=window,
        )
        rows = self._rows(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            window=window,
        )
        breakdown: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = f"{row.get('provider') or 'unknown'}/{row.get('model') or 'unknown'}"
            entry = breakdown.setdefault(
                key,
                {
                    "provider": row.get("provider") or "unknown",
                    "model": row.get("model") or "unknown",
                    "calls": 0,
                    "tokens": 0,
                    "duration_ms": 0,
                    "cost_placeholder": 0.0,
                    "priced_cost_placeholder": 0.0,
                },
            )
            entry["calls"] += 1
            entry["tokens"] += int(row.get("token_count") or 0)
            entry["duration_ms"] += int(row.get("duration_ms") or 0)
            entry["cost_placeholder"] = round(
                entry["cost_placeholder"] + self._row_cost(row), 6
            )
            entry["priced_cost_placeholder"] = round(
                entry["priced_cost_placeholder"] + self._priced_cost(row), 6
            )
        selected = usage["usage"]
        return {
            "tenant_id": tenant_id,
            "project_id": project_id,
            "user_id": user_id,
            "billing_enabled": bool(
                getattr(self.settings, "billing_enabled", False)
            ),
            "currency": self.price_table_info.get("currency")
            or getattr(self.settings, "billing_currency", "USD"),
            "window": window,
            "period": {"window": window, "generated_at": _now().isoformat()},
            "summary": selected,
            "usage": usage,
            "by_provider_model": sorted(
                breakdown.values(), key=lambda item: item["priced_cost_placeholder"], reverse=True
            ),
            "price_table": {
                "source": self.price_table_info.get("source"),
                "path": self.price_table_info.get("path"),
                "degraded": bool(self.price_table_info.get("degraded")),
                "degradation_reason": self.price_table_info.get(
                    "degradation_reason"
                ),
            },
        }

    def costs(
        self,
        *,
        group_by: str = "tenant",
        tenant_id: str | None = None,
        window: str = "all",
        project_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        group = str(group_by or "tenant").strip().casefold()
        if group not in {"tenant", "project", "model", "day"}:
            raise ValidationError(
                "invalid group_by",
                details={"allowed": ["tenant", "project", "model", "day"]},
            )
        rows = self._rows(
            tenant_id=tenant_id,
            project_id=project_id,
            user_id=user_id,
            window=window,
        )
        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            if group == "tenant":
                key = str(row.get("tenant_id") or "unknown")
                labels: dict[str, Any] = {"tenant_id": key}
            elif group == "project":
                key = str(row.get("project_id") or "unassigned")
                labels = {"project_id": row.get("project_id")}
            elif group == "model":
                key = f"{row.get('provider') or 'unknown'}/{row.get('model') or 'unknown'}"
                labels = {
                    "provider": row.get("provider") or "unknown",
                    "model": row.get("model") or "unknown",
                }
            else:
                key = str(row.get("created_at") or "")[:10] or "unknown"
                labels = {"day": key}
            entry = groups.setdefault(
                key,
                {
                    "group": key,
                    **labels,
                    "calls": 0,
                    "tokens": 0,
                    "duration_ms": 0,
                    "cost_placeholder": 0.0,
                    "priced_cost_placeholder": 0.0,
                    "task_ids": set(),
                    "harness_versions": set(),
                },
            )
            entry["calls"] += 1
            entry["tokens"] += int(row.get("token_count") or 0)
            entry["duration_ms"] += int(row.get("duration_ms") or 0)
            entry["cost_placeholder"] = round(
                entry["cost_placeholder"] + self._row_cost(row), 6
            )
            entry["priced_cost_placeholder"] = round(
                entry["priced_cost_placeholder"] + self._priced_cost(row), 6
            )
            if row.get("task_id"):
                entry["task_ids"].add(str(row.get("task_id")))
            if row.get("harness_version"):
                entry["harness_versions"].add(str(row.get("harness_version")))
        items: list[dict[str, Any]] = []
        for entry in groups.values():
            entry["task_count"] = len(entry.pop("task_ids"))
            entry["harness_versions"] = sorted(entry.pop("harness_versions"))
            items.append(entry)
        items.sort(key=lambda item: item["priced_cost_placeholder"], reverse=True)
        totals = self._aggregate(rows)
        totals["task_count"] = len({row.get("task_id") for row in rows if row.get("task_id")})
        return {
            "group_by": group,
            "tenant_id": tenant_id,
            "window": window,
            "currency": self.price_table_info.get("currency")
            or getattr(self.settings, "billing_currency", "USD"),
            "count": len(items),
            "items": items,
            "totals": totals,
            "degraded": bool(self.price_table_info.get("degraded")),
            "degradation_reason": self.price_table_info.get("degradation_reason"),
        }

    def metrics_summary(self) -> dict[str, Any]:
        try:
            usage = self.db.fetchone(
                "SELECT COUNT(*) AS calls, COALESCE(SUM(token_count), 0) AS tokens, "
                "COALESCE(SUM(cost_placeholder), 0) AS cost FROM model_usage"
            ) or {}
            return {
                "calls": int(usage.get("calls") or 0),
                "tokens": int(usage.get("tokens") or 0),
                "cost_placeholder": round(float(usage.get("cost") or 0.0), 6),
                "price_table_degraded": bool(self.price_table_info.get("degraded")),
            }
        except Exception:
            return {}


__all__ = ["UsageBillingService"]
