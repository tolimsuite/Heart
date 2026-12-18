from __future__ import annotations

import hashlib
from typing import Any

from app.infrastructure.providers.base import ProviderAdapter, ProviderRequest, ProviderResponse


class MockProvider(ProviderAdapter):
    provider_name = "mock"

    _HIGH_QUALITY_METRICS: dict[str, float] = {
        "coherence": 0.97,
        "style_consistency": 0.96,
        "alignment": 0.96,
        "composition": 0.95,
        "av_sync": 0.97,
        "flicker": 0.98,
        "occlusion": 0.96,
        "extra_limbs": 0.99,
        "subtitle_integrity": 0.98,
    }
    _FAILED_QUALITY_METRICS: dict[str, float] = {
        "coherence": 0.28,
        "style_consistency": 0.30,
        "alignment": 0.27,
        "composition": 0.29,
        "av_sync": 0.24,
        "flicker": 0.23,
        "occlusion": 0.21,
        "extra_limbs": 0.22,
        "subtitle_integrity": 0.31,
    }

    def invoke(self, request: ProviderRequest) -> ProviderResponse:
        simulation_mode = self._find_simulation_mode(request)
        quality_fail = simulation_mode == "quality_fail"
        metrics = dict(
            self._FAILED_QUALITY_METRICS
            if quality_fail
            else self._HIGH_QUALITY_METRICS
        )

        digest = hashlib.sha256(
            "|".join(
                (
                    request.task_id,
                    request.trace_id,
                    request.model,
                    request.prompt,
                )
            ).encode("utf-8")
        ).hexdigest()
        artifact_uri = f"local://generations/{request.task_id}.json"
        content = (
            f"mock generation completed for task {request.task_id}; "
            f"model={request.model}; digest={digest[:16]}"
        )
        metadata: dict[str, Any] = {
            "received_prompt": request.prompt,
            "quality_metrics": metrics,
            "simulation_mode": simulation_mode or "quality_pass",
            "deterministic": True,
            "deterministic_digest": digest,
            "task_id": request.task_id,
            "trace_id": request.trace_id,
            "provider": self.provider_name,
            "artifact_format": "application/json",
        }
        return ProviderResponse(
            content=content,
            artifact_uri=artifact_uri,
            provider=self.provider_name,
            model_version=request.model,
            metadata=metadata,
        )

    @classmethod
    def _find_simulation_mode(cls, request: ProviderRequest) -> str:
        for container in (request.params, request.metadata):
            mode = cls._search_simulation_mode(container)
            if mode is not None:
                return mode
        return ""

    @classmethod
    def _search_simulation_mode(cls, value: Any) -> str | None:
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).casefold() == "simulation_mode":
                    if isinstance(item, str):
                        return item.strip().casefold()
                nested = cls._search_simulation_mode(item)
                if nested is not None:
                    return nested
        elif isinstance(value, list):
            for item in value:
                nested = cls._search_simulation_mode(item)
                if nested is not None:
                    return nested
        return None
