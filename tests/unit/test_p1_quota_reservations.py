from __future__ import annotations

from pathlib import Path

import pytest

from app.capabilities.generation.routing.quota import QuotaService
from app.domain.errors import GatewayError
from app.infrastructure.persistence.database import Database


def _quota(tmp_path: Path, **kwargs) -> tuple[QuotaService, Database]:
    db = Database(tmp_path / "quota.sqlite")
    db.init_schema()
    return QuotaService(db, enabled=True, **kwargs), db


def test_quota_reservation_blocks_concurrent_overrun_and_settle_records_usage(tmp_path: Path) -> None:
    quota, db = _quota(tmp_path, max_calls=1, max_tokens=1000, max_duration_ms=10_000)
    first = quota.reserve(
        tenant_id="tenant_a", user_id="user_a", project_id="p1", task_id="task_1",
        calls=1, tokens=100, duration_ms=500,
    )
    assert first["status"] == "reserved"
    state = quota.check(tenant_id="tenant_a", user_id="user_a", project_id="p1")
    assert state["exceeded"] is True
    assert state["usage"]["reserved"]["calls"] == 1
    with pytest.raises(GatewayError) as excinfo:
        quota.reserve(tenant_id="tenant_a", user_id="user_a", project_id="p1", calls=1)
    assert excinfo.value.code == "quota_exceeded"

    usage_id = quota.settle(
        first["id"],
        tokens=600,
        duration_ms=700,
        cost_amount=0.12,
        provider="tencent",
        model="hy4-flash",
        currency="CNY",
    )
    assert usage_id
    assert quota.check(tenant_id="tenant_a")["usage"]["reserved"]["calls"] == 0
    ledger = quota.ledger(tenant_id="tenant_a", task_id="task_1")
    assert ledger["items"][0]["cost"] == 0.12
    assert ledger["items"][0]["token_count"] == 600
    assert quota.settle(first["id"], tokens=10) is None


def test_released_reservation_does_not_consume_quota(tmp_path: Path) -> None:
    quota, _ = _quota(tmp_path, max_calls=1)
    r = quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    assert quota.release(r["id"]) is True
    assert quota.check(tenant_id="tenant_a")["exceeded"] is False
    second = quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    assert second["status"] == "reserved"
    with pytest.raises(GatewayError):
        quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    assert quota.release(r["id"]) is False


def test_tenant_and_project_limit_overrides(tmp_path: Path) -> None:
    quota, _ = _quota(tmp_path, max_calls=100, max_tokens=1000)
    assert quota.limits_for("tenant_a")["max_calls"] == 100
    quota.set_limits(tenant_id="tenant_a", max_calls=2, max_tokens=10)
    assert quota.limits_for("tenant_a")["max_calls"] == 2
    quota.set_limits(tenant_id="tenant_a", project_id="p_budget", max_calls=1)
    assert quota.limits_for("tenant_a", "p_budget")["max_calls"] == 1
    assert quota.limits_for("tenant_a")["max_calls"] == 2
    first = quota.reserve(tenant_id="tenant_a", user_id="user_a", project_id="p_budget", calls=1)
    assert first["status"] == "reserved"
    with pytest.raises(GatewayError):
        quota.reserve(tenant_id="tenant_a", user_id="user_b", project_id="p_budget", calls=1)


def test_expired_reservation_is_ignored(tmp_path: Path) -> None:
    quota, db = _quota(tmp_path, max_calls=1)
    r = quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    db.execute(
        "UPDATE quota_reservation SET expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", r["id"]),
    )
    assert quota.check(tenant_id="tenant_a")["exceeded"] is False
    second = quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    assert second["id"] != r["id"]

def test_quota_reservations_are_atomic_under_concurrency(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    quota, _ = _quota(tmp_path, max_calls=1)

    def attempt(index: int):
        try:
            return quota.reserve(
                tenant_id="tenant_a", user_id=f"user_{index}", calls=1
            )["id"]
        except GatewayError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))
    assert sum(1 for item in results if item == "quota_exceeded") == 5
    assert sum(1 for item in results if item.startswith("qres_")) == 1
    assert quota.check(tenant_id="tenant_a")["usage"]["reserved"]["calls"] == 1


def test_quota_cost_budget_and_limit_change_audit(tmp_path: Path) -> None:
    db = Database(tmp_path / "quota_audit.sqlite")
    db.init_schema()
    audit_rows: list[dict] = []

    class _Audit:
        def log(self, action, **kwargs):
            audit_rows.append({"action": action, **kwargs})
            return "audit_1"

    quota = QuotaService(db, enabled=True, audit=_Audit())
    quota.set_limits(
        tenant_id="tenant_a", max_cost_amount=0.05, max_calls=100
    )
    assert quota.limits_for("tenant_a")["max_cost_amount"] == 0.05
    assert any(row["action"] == "quota.limits.updated" for row in audit_rows)
    reservation = quota.reserve(
        tenant_id="tenant_a", user_id="user_a", calls=1, cost_amount=0.02
    )
    assert quota.check(tenant_id="tenant_a")["exceeded"] is False
    quota.settle(
        reservation["id"], tokens=10, duration_ms=1, cost_amount=0.06, currency="CNY"
    )
    state = quota.check(tenant_id="tenant_a")
    assert state["exceeded"] is True
    assert state["metric"] == "cost_amount"
    assert state["remaining"]["cost_amount"] == 0.0
    with pytest.raises(GatewayError) as excinfo:
        quota.reserve(tenant_id="tenant_a", user_id="user_a", calls=1)
    assert excinfo.value.code == "quota_exceeded"
