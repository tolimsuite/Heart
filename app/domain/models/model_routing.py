"""V3-2 routing context, candidates, decision and policy helpers."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

ROUTING_STRATEGIES: tuple[str, ...] = ("quality", "cost", "availability", "balanced")


class RoutingRequirements(BaseModel):
    model_config = ConfigDict(extra="allow")

    duration_ms: int | None = None
    resolution: str | None = None
    aspect_ratio: str | None = None
    requires_audio: bool = False
    requires_reference_image: bool = False
    requires_first_last_frame: bool = False


class RoutingContext(BaseModel):
    model_config = ConfigDict(extra="allow")

    task_id: str = ""
    trace_id: str = ""
    tenant_id: str = ""
    user_id: str = ""
    project_id: str | None = None
    product: str | None = None
    requirements: RoutingRequirements = Field(default_factory=RoutingRequirements)
    preferred_provider: str | None = None
    preferred_model: str | None = None
    preferred_route_key: str | None = None
    strategy: str | None = None
    fallback_chain: list[str] = Field(default_factory=list)
    excluded_keys: list[str] = Field(default_factory=list)


class RoutingCandidate(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str
    model: str
    priority: int = 0
    score: float = 0.0
    reason: str = ""
    estimated_cost: float = 0.0
    price: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    version: str = "v1"
    region: str = "global"
    preferred: bool = False

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"

    def summary(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "reason": self.reason,
            "priority": self.priority,
            "score": self.score,
            "estimated_cost": self.estimated_cost,
            "version": self.version,
            "region": self.region,
        }


class RoutingDecision(BaseModel):
    model_config = ConfigDict(extra="allow")

    strategy: str = "quality"
    routing_enabled: bool = True
    selected: RoutingCandidate | None = None
    candidates: list[RoutingCandidate] = Field(default_factory=list)
    fallbacks: list[RoutingCandidate] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    degraded: bool = False
    degradation_reason: str | None = None
    quota_state: dict[str, Any] | None = None

    def summary(self) -> dict[str, Any]:
        selected = self.selected
        return {
            "enabled": self.routing_enabled,
            "strategy": self.strategy,
            "selected_provider": selected.provider if selected else None,
            "selected_model": selected.model if selected else None,
            "reason": (
                selected.reason
                if selected
                else (self.degradation_reason or "no_eligible_model")
            ),
            "fallbacks": [
                {
                    "provider": candidate.provider,
                    "model": candidate.model,
                    "reason": candidate.reason,
                }
                for candidate in self.fallbacks
            ],
            "attempts": list(self.attempts),
            "degraded": bool(self.degraded),
            "degradation_reason": self.degradation_reason,
        }


__all__ = [
    "ROUTING_STRATEGIES",
    "RoutingCandidate",
    "RoutingContext",
    "RoutingDecision",
    "RoutingRequirements",
]
