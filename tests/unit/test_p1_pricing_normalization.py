from __future__ import annotations

from pathlib import Path

from app.capabilities.generation.routing.pricing import (
    estimate_normalized_cost,
    normalize_model_price,
)
from app.capabilities.generation.routing.router import estimate_cost
from app.domain.models.model_routing import RoutingRequirements
from app.infrastructure.providers.model_registry import load_model_registry
from app.core.config.settings import Settings


ROOT = Path(__file__).resolve().parents[2]


def _registry():
    settings = Settings(
        base_dir=ROOT,
        data_dir=ROOT / "data-test",
        db_path=ROOT / "data-test" / "x.db",
        object_dir=ROOT / "data-test" / "objects",
        vector_path=ROOT / "data-test" / "vectors.json",
        harness_dir=ROOT / "configs" / "harness",
    )
    return load_model_registry(settings)


def test_every_catalog_price_normalizes_and_has_non_mock_estimate() -> None:
    registry = _registry()
    assert len(registry.models) >= 175
    zero_names = []
    priced_count = 0
    for entry in registry.models:
        normalized = normalize_model_price(entry.price)
        if not normalized["rates"]:
            # A model may be listed without provider price data; it must not be
            # reported as having a real price until the registry supplies one.
            continue
        priced_count += 1
        cost = estimate_cost(entry, RoutingRequirements(duration_ms=5000))
        if cost <= 0:
            zero_names.append(entry.model_name)
    assert priced_count >= 175
    assert "tripo-3d-rigging-check" in zero_names
    assert set(zero_names) <= {"tripo-3d-rigging-check"}


def test_tokenhub_charging_tokens_are_converted_per_thousand_tokens() -> None:
    registry = _registry()
    entry = next(item for item in registry.models if item.model_name == "hy4-flash")
    normalized = normalize_model_price(entry.price)
    assert normalized["currency"] == "CNY"
    assert normalized["rates"]["input_per_1k_tokens"] == 0.0005
    assert normalized["rates"]["output_per_1k_tokens"] == 0.002
    assert estimate_cost(entry, RoutingRequirements()) == 0.0025


def test_tiered_and_range_prices_normalize_to_positive_least_tier_estimate() -> None:
    registry = _registry()
    tiered = next(item for item in registry.models if item.model_name == "minimax-m3")
    normalized = normalize_model_price(tiered.price)
    assert len(normalized["tiers"]) >= 2
    assert "tokens" in normalized["billing_units"]
    assert estimate_cost(tiered, RoutingRequirements()) > 0

    range_priced = next(item for item in registry.models if item.model_name == "hy-3d-3.0")
    normalized_range = normalize_model_price(range_priced.price)
    assert normalized_range["rates"]["per_call"] == 37.5
    assert estimate_normalized_cost(normalized_range, RoutingRequirements()) == 37.5

def test_compute_usage_cost_uses_input_and_output_token_rates() -> None:
    from app.capabilities.generation.routing.pricing import compute_usage_cost

    registry = _registry()
    entry = next(item for item in registry.models if item.model_name == "hy4-flash")
    result = compute_usage_cost(
        entry.price,
        {"prompt_tokens": 2000, "completion_tokens": 1000},
    )
    assert result["currency"] == "CNY"
    assert result["priced"] is True
    assert result["cost"] == 0.003


def test_compute_usage_cost_handles_per_second_and_range_per_call() -> None:
    from app.capabilities.generation.routing.pricing import compute_usage_cost

    per_second = {
        "currency": "CNY",
        "charging": [
            {
                "type": "Uniform",
                "items": [{"price": "0.02", "price_unit": "CNY per second"}],
            }
        ],
    }
    result = compute_usage_cost(per_second, {}, duration_ms=5000)
    assert result["cost"] == 0.1

    per_call = {
        "currency": "CNY",
        "charging": [
            {
                "type": "Uniform",
                "items": [{"price": "15~60", "price_unit": "credits per call"}],
            }
        ],
    }
    assert compute_usage_cost(per_call, {})["cost"] == 37.5


def test_quota_ledger_records_actual_cost_per_task(tmp_path: Path) -> None:
    from app.capabilities.generation.routing.quota import QuotaService
    from app.infrastructure.persistence.database import Database

    db = Database(tmp_path / "ledger.sqlite")
    db.init_schema()
    quota = QuotaService(db, enabled=True)
    quota.record(
        tenant_id="tenant_a",
        user_id="user_a",
        provider="tencent",
        model="hy4-flash",
        tokens=3000,
        duration_ms=5000,
        cost_amount=0.003,
        currency="CNY",
        task_id="task_a",
    )
    quota.record(
        tenant_id="tenant_a",
        user_id="user_a",
        provider="tencent",
        model="hy4-flash",
        tokens=1000,
        duration_ms=1000,
        cost_amount=0.0005,
        currency="CNY",
        task_id="task_b",
    )
    ledger = quota.ledger(tenant_id="tenant_a")
    assert ledger["count"] == 2
    assert ledger["total_cost"] == 0.0035
    one = quota.ledger(tenant_id="tenant_a", task_id="task_a")
    assert one["count"] == 1
    assert one["items"][0]["cost"] == 0.003
    assert one["items"][0]["currency"] == "CNY"
    assert one["items"][0]["token_count"] == 3000
    usage = quota.usage(tenant_id="tenant_a")
    assert usage["usage"]["cost_amount"] == 0.0035
