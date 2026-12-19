"""V3-2 model registry domain models and built-in defaults."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator


class ModelCapabilities(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_duration_ms: int = 60_000
    min_duration_ms: int = 0
    resolutions: list[str] = Field(default_factory=lambda: ["720p", "1080p"])
    aspect_ratios: list[str] = Field(default_factory=lambda: ["16:9"])
    supports_audio: bool = False
    supports_reference_image: bool = False
    supports_first_last_frame: bool = False


class UpstreamEndpointConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str | None = None
    base_url_env: str | None = None
    api_key_env: str | None = None
    auth_header: str = "Authorization"
    auth_prefix: str = "Bearer "
    auth_query_param: str | None = None
    extra_headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=300.0, gt=0, le=3600)

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        result = str(value).strip().rstrip("/")
        return result or None

    @field_validator("base_url_env")
    @classmethod
    def normalize_base_url_env(cls, value: str | None) -> str | None:
        result = str(value or "").strip()
        return result or None

    @model_validator(mode="after")
    def require_base_url_target(self):
        if not self.base_url and not self.base_url_env:
            raise ValueError("upstream base_url or base_url_env is required")
        return self


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str
    model_name: str
    route_key: str = Field(default="", validate_default=True)
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    price: dict[str, Any] = Field(default_factory=dict)
    rate_limit: dict[str, Any] = Field(default_factory=dict)
    region: str = "global"
    version: str = "v1"
    status: str = "active"
    priority: int = 0
    upstream: UpstreamEndpointConfig | None = None
    modality: str | None = None
    task: str | None = None
    availability: str = "on_demand"

    @field_validator("route_key", mode="before")
    @classmethod
    def default_route_key(cls, value: Any, info: ValidationInfo) -> str:
        route_key = str(value or "").strip()
        if route_key:
            return route_key
        provider = str(info.data.get("provider") or "")
        model_name = str(info.data.get("model_name") or "")
        return f"{provider}:{model_name}"

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model_name}"


class ModelRegistry(BaseModel):
    model_config = ConfigDict(extra="allow")

    version: str = "v1"
    models: list[ModelEntry] = Field(default_factory=list)
    source: str = "builtin"
    degraded: bool = False
    degradation_reason: str | None = None

    def active_models(self) -> list[ModelEntry]:
        return [
            entry
            for entry in self.models
            if str(entry.status).strip().casefold() == "active"
        ]

    def by_provider(self, provider: str) -> list[ModelEntry]:
        normalized = (provider or "").strip().casefold()
        return [
            entry
            for entry in self.models
            if entry.provider.casefold() == normalized
        ]

    def by_route_key(self, route_key: str) -> list[ModelEntry]:
        normalized = str(route_key or "").strip().casefold()
        if not normalized:
            return []
        return [
            entry
            for entry in self.models
            if str(getattr(entry, "route_key", "") or entry.key).strip().casefold()
            == normalized
        ]

    def has_route_key(self, route_key: str) -> bool:
        return bool(self.by_route_key(route_key))

    def find(self, key_or_provider: str) -> ModelEntry | None:
        text = (key_or_provider or "").strip()
        if not text:
            return None
        if ":" in text:
            provider, model = text.split(":", 1)
            entry = self.find_provider_model(provider, model)
            if entry is not None:
                return entry
        entries = self.by_provider(text)
        if entries:
            return max(entries, key=lambda item: item.priority)
        return None

    def find_provider_model(
        self, provider: str, model_name: str | None = None
    ) -> ModelEntry | None:
        provider_key = (provider or "").strip().casefold()
        model_key = (model_name or "").strip().casefold()
        for entry in self.models:
            if entry.provider.casefold() != provider_key:
                continue
            if model_key and entry.model_name.casefold() != model_key:
                continue
            return entry
        return None

    def to_public(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "source": self.source,
            "degraded": bool(self.degraded),
            "degradation_reason": self.degradation_reason,
            "count": len(self.models),
            "models": [entry.model_dump() for entry in self.models],
        }


def _default_models() -> list[ModelEntry]:
    return [
        ModelEntry(
            provider="mock",
            model_name="seedance-mock-v1",
            route_key="right-hand.video.mock",
            capabilities=ModelCapabilities(
                max_duration_ms=10_000,
                min_duration_ms=1_000,
                resolutions=["720p", "1080p"],
                aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
                supports_audio=True,
                supports_reference_image=True,
                supports_first_last_frame=True,
            ),
            price={
                "currency": "placeholder",
                "per_1k_tokens": 0.0,
                "per_second": 0.0,
            },
            rate_limit={"requests_per_minute": 60, "concurrent_jobs": 1},
            region="local",
            version="v1",
            status="active",
            priority=10,
        ),
        ModelEntry(
            provider="doubao",
            model_name="doubao-seed-1-6",
            route_key="right-hand.text.doubao",
            capabilities=ModelCapabilities(
                max_duration_ms=60_000,
                min_duration_ms=1_000,
                resolutions=["720p", "1080p"],
                aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
                supports_audio=True,
                supports_reference_image=True,
                supports_first_last_frame=False,
            ),
            price={
                "currency": "placeholder",
                "per_1k_tokens": 0.0008,
                "per_second": 0.0,
            },
            rate_limit={"requests_per_minute": 60, "tokens_per_minute": 100_000},
            region="cn-beijing",
            version="v1",
            status="active",
            priority=70,
        ),
        ModelEntry(
            provider="seedance",
            model_name="seedance-1-0-pro",
            route_key="right-hand.video.seedance-pro",
            capabilities=ModelCapabilities(
                max_duration_ms=60_000,
                min_duration_ms=1_000,
                resolutions=["480p", "720p", "1080p"],
                aspect_ratios=["16:9", "9:16", "1:1", "4:3"],
                supports_audio=True,
                supports_reference_image=True,
                supports_first_last_frame=True,
            ),
            price={
                "currency": "placeholder",
                "per_1k_tokens": 0.0,
                "per_second": 0.02,
            },
            rate_limit={"concurrent_jobs": 5, "requests_per_minute": 30},
            region="cn-beijing",
            version="v1",
            status="active",
            priority=90,
        ),
        ModelEntry(
            provider="seedance",
            model_name="seedance-1-0-lite",
            route_key="right-hand.video.seedance-lite",
            capabilities=ModelCapabilities(
                max_duration_ms=30_000,
                min_duration_ms=1_000,
                resolutions=["480p", "720p"],
                aspect_ratios=["16:9", "9:16", "1:1"],
                supports_audio=True,
                supports_reference_image=True,
                supports_first_last_frame=False,
            ),
            price={
                "currency": "placeholder",
                "per_1k_tokens": 0.0,
                "per_second": 0.01,
            },
            rate_limit={"concurrent_jobs": 3, "requests_per_minute": 60},
            region="cn-beijing",
            version="v1",
            status="active",
            priority=50,
        ),
    ]


def builtin_model_registry() -> ModelRegistry:
    return ModelRegistry(
        version="v1",
        models=_default_models(),
        source="builtin",
        degraded=False,
        degradation_reason=None,
    )


__all__ = [
    "ModelCapabilities",
    "ModelEntry",
    "ModelRegistry",
    "builtin_model_registry",
]
