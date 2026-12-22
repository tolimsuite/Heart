"""Default V3-2 ModelRouter: strategy scoring + capability gates."""

from __future__ import annotations

from typing import Any, Callable

from app.domain.errors import GatewayError
from app.domain.models.model_registry import ModelEntry, ModelRegistry
from app.domain.models.model_routing import (
    ROUTING_STRATEGIES,
    RoutingCandidate,
    RoutingContext,
    RoutingDecision,
    RoutingRequirements,
)
from app.domain.ports.model_router import ModelRouter
from app.capabilities.generation.routing.pricing import (
    estimate_normalized_cost,
    normalize_model_price,
)


_NON_GENERATION_TASKS = frozenset(
    {
        "text_embedding",
        "multimodal_embedding",
        "text_rerank",
        "speech_recognition",
        "voice_clone",
    }
)


def _normalize_resolution(value: Any) -> str:
    return str(value or "").strip().casefold()


def _normalize_ratio(value: Any) -> str:
    text = str(value or "").strip().replace("：", ":").replace(" ", "")
    text = text.replace("x", ":").replace("X", ":")
    return text.casefold()


def capability_mismatches(
    entry: ModelEntry | Any, requirements: RoutingRequirements
) -> list[str]:
    capabilities = (
        entry.capabilities
        if hasattr(entry, "capabilities")
        else (entry or {}).get("capabilities", {})
    )
    if hasattr(capabilities, "model_dump"):
        data = capabilities.model_dump()
    elif isinstance(capabilities, dict):
        data = capabilities
    else:
        data = {}

    reasons: list[str] = []
    duration = requirements.duration_ms
    if duration is not None:
        maximum = data.get("max_duration_ms")
        minimum = data.get("min_duration_ms", 0)
        try:
            maximum_int = int(maximum) if maximum is not None else None
        except (TypeError, ValueError):
            maximum_int = None
        try:
            minimum_int = int(minimum) if minimum is not None else 0
        except (TypeError, ValueError):
            minimum_int = 0
        # max_duration_ms=0 means the capability has no duration limit (for example text/chat routes).

        if maximum_int is not None and maximum_int > 0 and int(duration) > maximum_int:
            reasons.append(f"duration_ms_exceeds:{int(duration)}>{maximum_int}")
        if minimum_int and int(duration) < minimum_int:
            reasons.append(f"duration_ms_below_min:{int(duration)}<{minimum_int}")

    resolution = requirements.resolution
    if resolution:
        allowed = {
            _normalize_resolution(item)
            for item in (data.get("resolutions") or [])
            if isinstance(item, (str, int, float))
        }
        if allowed and _normalize_resolution(resolution) not in allowed:
            reasons.append(f"resolution_unsupported:{resolution}")

    aspect_ratio = requirements.aspect_ratio
    if aspect_ratio:
        allowed_ratios = {
            _normalize_ratio(item)
            for item in (data.get("aspect_ratios") or [])
            if isinstance(item, (str, int, float))
        }
        if allowed_ratios and _normalize_ratio(aspect_ratio) not in allowed_ratios:
            reasons.append(f"aspect_ratio_unsupported:{aspect_ratio}")

    if requirements.requires_audio and not bool(
        data.get("supports_audio", False)
    ):
        reasons.append("audio_not_supported")
    if requirements.requires_reference_image and not bool(
        data.get("supports_reference_image", False)
    ):
        reasons.append("reference_image_not_supported")
    if requirements.requires_first_last_frame and not bool(
        data.get("supports_first_last_frame", False)
    ):
        reasons.append("first_last_frame_not_supported")
    return reasons


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def estimate_cost(entry: ModelEntry, requirements: RoutingRequirements) -> float:
    price = dict(entry.price or {})
    has_legacy_flat = any(
        key in price for key in ("per_second", "per_1k_tokens", "per_1000_tokens")
    )
    if has_legacy_flat:
        total = 0.0
        per_second = _number(price.get("per_second"))
        if per_second is not None:
            seconds = float(requirements.duration_ms or 0) / 1000.0
            total += max(0.0, per_second) * max(0.0, seconds)
        per_1k = _number(price.get("per_1k_tokens", price.get("per_1000_tokens")))
        if per_1k is not None:
            total += max(0.0, per_1k)
        if per_second is not None or per_1k is not None:
            return round(total, 6)
    normalized = normalize_model_price(price)
    return estimate_normalized_cost(normalized, requirements)


def _availability_state(
    circuit_breaker: Any, key: str
) -> tuple[bool, str, float]:
    if circuit_breaker is None or not getattr(circuit_breaker, "enabled", False):
        return True, "closed", 1.0
    allowed, state = circuit_breaker.allow(key)
    if not allowed:
        return False, state, 0.0
    return True, state, 0.5 if state == "half_open" else 1.0


class DefaultModelRouter(ModelRouter):
    """Strategy-driven router that never invokes providers itself."""

    def __init__(
        self,
        *,
        registry: ModelRegistry,
        provider_registry: Any | None = None,
        circuit_breaker: Any | None = None,
        quota_service: Any | None = None,
        strategy: str = "quality",
        enabled: bool = True,
        provider_finder: Callable[[str], Any | None] | None = None,
    ) -> None:
        self.registry = registry
        self.provider_registry = provider_registry
        self.provider_finder = provider_finder
        self.circuit_breaker = circuit_breaker
        self.quota_service = quota_service
        self.strategy = (strategy or "quality").strip().casefold() or "quality"
        self.enabled = bool(enabled)

    def _find_provider(self, provider: str) -> Any | None:
        if self.provider_finder is not None:
            try:
                return self.provider_finder(provider)
            except Exception:
                return None
        if self.provider_registry is None:
            return None
        finder = getattr(self.provider_registry, "find", None)
        if callable(finder):
            try:
                return finder(provider)
            except Exception:
                return None
        return None

    def _provider_availability(
        self, provider: str
    ) -> tuple[bool, str, dict[str, Any]]:
        if self.provider_registry is None and self.provider_finder is None:
            return True, "unknown", {}
        adapter = self._find_provider(provider)
        if adapter is None:
            return False, "provider_not_registered", {}
        configured = bool(getattr(adapter, "configured", True))
        health = str(getattr(adapter, "health", "healthy") or "healthy").casefold()
        info = {"configured": configured, "health": health}
        if not configured or health == "unconfigured":
            return False, "provider_unconfigured", info
        if health in {"unhealthy", "down", "failed"}:
            return False, f"provider_{health}", info
        return True, health, info

    def select(self, context: RoutingContext) -> RoutingDecision:
        preferred_route_key = (context.preferred_route_key or "").strip().casefold()
        if preferred_route_key and not self.registry.has_route_key(preferred_route_key):
            raise GatewayError(
                f"route_key not found in model registry: {context.preferred_route_key}",
                code="route_key_not_found",
                status_code=404,
                details={"route_key": context.preferred_route_key},
            )
        raw_strategy = (context.strategy or self.strategy or "quality").strip().casefold()
        degraded = False
        degradation_reason: str | None = None
        if raw_strategy not in ROUTING_STRATEGIES:
            degraded = True
            degradation_reason = f"invalid_routing_strategy:{raw_strategy}"
            strategy = "quality"
        else:
            strategy = raw_strategy

        quota_state = None
        if self.quota_service is not None:
            try:
                quota_state = self.quota_service.check(
                    tenant_id=context.tenant_id,
                    project_id=context.project_id,
                    user_id=context.user_id,
                )
            except Exception:
                quota_state = None
        quota_blocked = bool(
            quota_state
            and quota_state.get("enabled")
            and quota_state.get("exceeded")
        )
        quota_fallback_mock = bool(
            quota_blocked and quota_state and quota_state.get("fallback_to_mock")
        )

        attempts: list[dict[str, Any]] = []
        eligible: list[tuple[ModelEntry, float, float, float, str]] = []
        excluded = {str(key).casefold() for key in (context.excluded_keys or [])}
        preferred_provider = (context.preferred_provider or "").strip().casefold()
        preferred_model = (context.preferred_model or "").strip().casefold()

        for entry in self.registry.models:
            provider = entry.provider
            model = entry.model_name
            key = entry.key
            base_attempt: dict[str, Any] = {
                "provider": provider,
                "model": model,
                "key": key,
                "eligible": False,
                "reason": "",
            }
            if str(getattr(entry, "task", "") or "").strip().casefold() in _NON_GENERATION_TASKS:
                base_attempt["reason"] = "not_a_generation_task"
                attempts.append(base_attempt)
                continue
            if preferred_route_key:
                entry_route_key = str(
                    getattr(entry, "route_key", "") or key
                ).strip().casefold()
                if entry_route_key != preferred_route_key:
                    base_attempt["reason"] = "route_key_mismatch"
                    attempts.append(base_attempt)
                    continue
            if key.casefold() in excluded:
                base_attempt["reason"] = "excluded"
                attempts.append(base_attempt)
                continue
            status = str(entry.status or "active").strip().casefold()
            if status != "active":
                base_attempt["reason"] = f"model_status:{status}"
                attempts.append(base_attempt)
                continue
            mismatches = capability_mismatches(entry, context.requirements)
            if mismatches:
                base_attempt["reason"] = "capability_mismatch"
                base_attempt["mismatches"] = mismatches
                attempts.append(base_attempt)
                continue
            if quota_blocked:
                if provider.strip().casefold() == "mock" and quota_fallback_mock:
                    # Mock fallback is allowed when configured to degrade.
                    pass
                else:
                    base_attempt["reason"] = quota_state.get("reason") or "quota_exceeded"
                    attempts.append(base_attempt)
                    continue
            available, availability_reason, _info = self._provider_availability(
                provider
            )
            if not available:
                base_attempt["reason"] = availability_reason
                attempts.append(base_attempt)
                continue
            breaker_allowed, breaker_state, availability_rank = (
                _availability_state(self.circuit_breaker, key)
            )
            if not breaker_allowed:
                base_attempt["reason"] = f"circuit_open:{breaker_state}"
                attempts.append(base_attempt)
                continue

            cost = estimate_cost(entry, context.requirements)
            priority = float(entry.priority or 0)
            support_count = sum(
                1
                for attribute in (
                    "supports_audio",
                    "supports_reference_image",
                    "supports_first_last_frame",
                )
                if bool(getattr(entry.capabilities, attribute, False))
            )
            preference_match = (
                (preferred_model and model.casefold() == preferred_model)
                or (preferred_provider and provider.casefold() == preferred_provider)
            )
            reason = "eligible"
            if quota_blocked and quota_fallback_mock:
                reason = "quota_fallback_mock"
            base_attempt.update(
                {
                    "eligible": True,
                    "reason": reason,
                    "priority": int(priority),
                    "estimated_cost": cost,
                    "preferred": bool(preference_match),
                    "breaker_state": breaker_state,
                }
            )
            attempts.append(base_attempt)
            eligible.append(
                (entry, priority, cost, support_count, availability_rank)
            )

        # Separate the rows carrying preference so ordering can prefer them.
        pref_keys = {
            item[0].key
            for item in eligible
            if (
                (preferred_model and item[0].model_name.casefold() == preferred_model)
                or (
                    preferred_provider
                    and item[0].provider.casefold() == preferred_provider
                )
            )
        }
        preferred_rows = [item for item in eligible if item[0].key in pref_keys]
        other_rows = [item for item in eligible if item[0].key not in pref_keys]

        max_priority = max((row[1] for row in eligible), default=1.0) or 1.0
        max_cost = max((row[2] for row in eligible), default=0.0)

        def sort_key(row: tuple[ModelEntry, float, float, float, float]) -> Any:
            entry, priority, cost, support_count, availability_rank = row
            if strategy == "cost":
                return (cost, -priority, -support_count)
            if strategy == "availability":
                return (-availability_rank, -priority, cost)
            if strategy == "balanced":
                quality_norm = priority / max_priority if max_priority else 0.0
                cost_norm = (
                    1.0 - (cost / max_cost) if max_cost > 0 else 1.0
                )
                balanced = (
                    0.5 * quality_norm
                    + 0.3 * cost_norm
                    + 0.2 * availability_rank
                )
                return (-balanced, -priority, cost)
            # quality: higher priority + broader capability match first.
            return (-(priority + support_count * 2.0), cost, -priority)

        preferred_rows.sort(key=sort_key)
        other_rows.sort(key=sort_key)
        ordered_rows = preferred_rows + other_rows

        # Configured fallback chain keeps the strategy top choice as primary
        # and orders the remaining candidates by the configured chain first.
        chain = [str(item).strip() for item in (context.fallback_chain or []) if str(item).strip()]
        if chain and ordered_rows:
            primary = ordered_rows[0]
            rest = ordered_rows[1:]
            chained: list[tuple[ModelEntry, float, float, float, float]] = []
            remaining = list(rest)
            for token in chain:
                token_key = token.casefold()
                for row in list(remaining):
                    entry = row[0]
                    if (
                        entry.key.casefold() == token_key
                        or entry.provider.casefold() == token_key
                        or entry.model_name.casefold() == token_key
                    ):
                        chained.append(row)
                        remaining.remove(row)
                        break
            ordered_rows = [primary] + chained + remaining

        candidates: list[RoutingCandidate] = []
        for (
            entry,
            priority,
            cost,
            support_count,
            availability_rank,
        ) in ordered_rows:
            preference_match = entry.key in pref_keys
            if strategy == "cost":
                # Lower cost is better; expose a monotonic convenience score.
                score = round(1.0 / (1.0 + cost), 6)
            elif strategy == "availability":
                score = round(availability_rank, 6)
            elif strategy == "balanced":
                quality_norm = priority / max_priority if max_priority else 0.0
                cost_norm = 1.0 - (cost / max_cost) if max_cost > 0 else 1.0
                score = round(
                    0.5 * quality_norm + 0.3 * cost_norm + 0.2 * availability_rank,
                    6,
                )
            else:
                score = round(priority + support_count * 2.0, 6)
            reason = "preferred" if preference_match else "strategy_match"
            if quota_blocked and quota_fallback_mock and entry.provider.casefold() == "mock":
                reason = "quota_fallback_mock"
            candidates.append(
                RoutingCandidate(
                    provider=entry.provider,
                    model=entry.model_name,
                    priority=int(entry.priority),
                    score=score,
                    reason=reason,
                    estimated_cost=cost,
                    price=dict(entry.price),
                    capabilities=entry.capabilities.model_dump(),
                    version=entry.version,
                    region=entry.region,
                    preferred=bool(preference_match),
                )
            )

        selected = candidates[0] if candidates else None
        fallbacks = candidates[1:] if len(candidates) > 1 else []
        if selected is None:
            degraded = True
            if degradation_reason is None:
                degradation_reason = (
                    quota_state.get("reason")
                    if quota_blocked and quota_state
                    else "no_eligible_model"
                )
        else:
            if quota_blocked and quota_fallback_mock:
                degraded = True
                degradation_reason = quota_state.get("reason") or "quota_exceeded"
            elif selected.provider.casefold() == "mock":
                skipped_for_fallback = any(
                    not attempt.get("eligible")
                    and (
                        str(attempt.get("reason", "")).startswith("provider_")
                        or str(attempt.get("reason", "")).startswith("circuit_open")
                        or "quota" in str(attempt.get("reason", ""))
                    )
                    for attempt in attempts
                )
                if skipped_for_fallback:
                    degraded = True
                    degradation_reason = (
                        "fallback_to_mock:no_available_provider"
                    )
        return RoutingDecision(
            strategy=strategy,
            routing_enabled=self.enabled,
            selected=selected,
            candidates=candidates,
            fallbacks=fallbacks,
            attempts=attempts,
            degraded=degraded,
            degradation_reason=degradation_reason,
            quota_state=quota_state,
        )


__all__ = [
    "DefaultModelRouter",
    "capability_mismatches",
    "estimate_cost",
]
