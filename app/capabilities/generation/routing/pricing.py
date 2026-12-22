from __future__ import annotations

import re
from typing import Any, Mapping

from app.domain.models.model_routing import RoutingRequirements


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    match = re.fullmatch(
        r"([0-9]+(?:\.[0-9]+)?)\s*(?:-|~|～|–|—)\s*([0-9]+(?:\.[0-9]+)?)",
        text,
    )
    if match:
        return (float(match.group(1)) + float(match.group(2))) / 2.0
    try:
        return float(text)
    except ValueError:
        return None


def _component(item: Mapping[str, Any]) -> str:
    text = " ".join(str(item.get(key) or "") for key in ("price_name", "condition", "name")).casefold()
    if "output" in text or "completion" in text:
        return "output"
    if "cache" in text or "hit" in text:
        return "cache"
    if "input" in text or "prompt" in text or "masukkan" in text:
        return "input"
    return "generic"


def _parse_rates(items: Any) -> dict[str, float]:
    rates: dict[str, float] = {}
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        value = _number(item.get("price"))
        if value is None or value < 0:
            continue
        unit = str(item.get("price_unit") or "").strip().casefold()
        component = _component(item)
        if "million tokens" in unit:
            value = value / 1000.0
            rates[f"{component}_per_1k_tokens"] = value
        elif "per 1k token" in unit or "per 1000 token" in unit:
            rates[f"{component}_per_1k_tokens"] = value
        elif "per second" in unit:
            rates["per_second"] = value
        elif "per minute" in unit:
            rates["per_second"] = value / 60.0
        elif "per call" in unit or "per request" in unit:
            rates["per_call"] = value
        elif "per image" in unit:
            rates["per_call"] = value
    return rates


def normalize_model_price(price: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = dict(price or {})
    currency = str(raw.get("currency") or "CNY").strip() or "CNY"
    flat_rates: dict[str, float] = {}
    per_second = _number(raw.get("per_second"))
    if per_second is not None and per_second >= 0:
        flat_rates["per_second"] = per_second
    per_1k = _number(raw.get("per_1k_tokens", raw.get("per_1000_tokens")))
    if per_1k is not None and per_1k >= 0:
        flat_rates["generic_per_1k_tokens"] = per_1k
    for component in ("input", "output", "cache"):
        value = _number(raw.get(component))
        if value is None or value < 0:
            continue
        unit = str(raw.get("unit") or "").strip().casefold()
        if "million token" in unit:
            value = value / 1000.0
        flat_rates[f"{component}_per_1k_tokens"] = value
    tiers: list[dict[str, Any]] = []
    for charge in raw.get("charging") or []:
        if not isinstance(charge, Mapping):
            continue
        rates = _parse_rates(charge.get("items"))
        explicit = {
            "input_per_1k_tokens": _number(charge.get("InputPrice")),
            "output_per_1k_tokens": _number(charge.get("OutputPrice")),
            "cache_per_1k_tokens": _number(charge.get("CachePrice")),
        }
        unit_hint = str(charge.get("InputOutputUnit") or "").casefold()
        for key, value in explicit.items():
            if value is None or value < 0:
                continue
            if "million token" in unit_hint:
                value = value / 1000.0
            rates.setdefault(key, value)
        if not rates:
            continue
        tiers.append(
            {
                "name": str(charge.get("name") or ""),
                "type": str(charge.get("type") or ""),
                "charge_unit": str(charge.get("charge_unit") or ""),
                "rates": rates,
            }
        )
    aggregate: dict[str, float] = dict(flat_rates)
    if not aggregate and tiers:
        for tier in tiers:
            for key, value in tier["rates"].items():
                aggregate.setdefault(key, value)
    billing_units: set[str] = set()
    for rates in [flat_rates, *[tier["rates"] for tier in tiers]]:
        if any(key.endswith("_per_1k_tokens") for key in rates):
            billing_units.add("tokens")
        if "per_second" in rates:
            billing_units.add("seconds")
        if "per_call" in rates:
            billing_units.add("calls")
    return {
        "currency": currency,
        "source": str(raw.get("source") or ""),
        "rates": aggregate,
        "tiers": tiers,
        "billing_units": sorted(billing_units),
        "normalized": True,
    }


def _estimate_rates(rates: Mapping[str, float], requirements: RoutingRequirements) -> tuple[float, bool]:
    total = 0.0
    priced = False
    if "per_second" in rates:
        seconds = max(0.0, float(requirements.duration_ms or 0) / 1000.0)
        total += max(0.0, rates["per_second"]) * seconds
        priced = True
    if "per_call" in rates:
        total += max(0.0, rates["per_call"])
        priced = True
    generic = rates.get("generic_per_1k_tokens")
    input_rate = rates.get("input_per_1k_tokens")
    output_rate = rates.get("output_per_1k_tokens")
    if generic is not None:
        total += max(0.0, generic)
        priced = True
    if input_rate is not None or output_rate is not None:
        total += max(0.0, input_rate if input_rate is not None else 0.0)
        total += max(0.0, output_rate if output_rate is not None else 0.0)
        priced = True
    return total, priced


def estimate_normalized_cost(
    normalized: Mapping[str, Any], requirements: RoutingRequirements
) -> float:
    tiers = normalized.get("tiers") or []
    if not tiers:
        cost, priced = _estimate_rates(normalized.get("rates") or {}, requirements)
        return round(cost, 6) if priced else 0.0
    costs: list[float] = []
    for tier in tiers:
        cost, priced = _estimate_rates(tier.get("rates") or {}, requirements)
        if priced:
            costs.append(cost)
    if not costs:
        cost, priced = _estimate_rates(normalized.get("rates") or {}, requirements)
        return round(cost, 6) if priced else 0.0
    return round(min(costs), 6)



def _token_value(usage: Mapping[str, Any], *names: str) -> float | None:
    for name in names:
        value = _number(usage.get(name))
        if value is not None and value >= 0:
            return value
    details = usage.get("details") if isinstance(usage.get("details"), Mapping) else {}
    for name in names:
        value = _number(details.get(name))
        if value is not None and value >= 0:
            return value
    return None


def compute_usage_cost(
    price: Mapping[str, Any] | None,
    usage: Mapping[str, Any] | None,
    *,
    duration_ms: int = 0,
    calls: int = 1,
) -> dict[str, Any]:
    normalized = normalize_model_price(price)
    tiers = normalized.get("tiers") or []
    rates: Mapping[str, float] = tiers[0]["rates"] if tiers else normalized.get("rates") or {}
    usage_data = dict(usage or {})
    input_tokens = _token_value(usage_data, "prompt_tokens", "input_tokens") or 0.0
    output_tokens = _token_value(usage_data, "completion_tokens", "output_tokens") or 0.0
    cache_tokens = _token_value(usage_data, "cache_read_input_tokens", "cached_tokens", "cache_tokens") or 0.0
    total_tokens = _token_value(usage_data, "total_tokens", "tokens")
    cost = 0.0
    priced = False
    input_rate = rates.get("input_per_1k_tokens")
    output_rate = rates.get("output_per_1k_tokens")
    cache_rate = rates.get("cache_per_1k_tokens")
    generic_rate = rates.get("generic_per_1k_tokens")
    if input_rate is not None or output_rate is not None or cache_rate is not None or generic_rate is not None:
        if input_tokens or output_tokens or cache_tokens:
            input_cost_rate = input_rate if input_rate is not None else generic_rate or 0.0
            output_cost_rate = output_rate if output_rate is not None else generic_rate or 0.0
            cost += input_tokens / 1000.0 * max(0.0, input_cost_rate)
            cost += output_tokens / 1000.0 * max(0.0, output_cost_rate)
            if cache_tokens:
                cache_cost_rate = cache_rate if cache_rate is not None else input_cost_rate
                cost += cache_tokens / 1000.0 * max(0.0, cache_cost_rate)
            priced = True
        elif total_tokens:
            if generic_rate is not None:
                blended = generic_rate
            else:
                available = [rate for rate in (input_rate, output_rate) if rate is not None]
                blended = sum(available) / len(available) if available else 0.0
            cost += total_tokens / 1000.0 * max(0.0, blended)
            priced = True
    if "per_second" in rates:
        cost += max(0.0, rates["per_second"]) * max(0.0, float(duration_ms or 0) / 1000.0)
        priced = True
    if "per_call" in rates:
        cost += max(0.0, rates["per_call"]) * max(1, int(calls or 1))
        priced = True
    return {
        "cost": round(cost, 6),
        "currency": normalized.get("currency") or "CNY",
        "priced": priced,
        "rates": dict(rates),
    }


__all__ = ["compute_usage_cost", "estimate_normalized_cost", "normalize_model_price"]
