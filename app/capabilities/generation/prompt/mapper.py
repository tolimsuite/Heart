from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.capabilities.generation.prompt.harness import HarnessResult
from app.domain.models.provider import ProviderRequest


class ProviderRequestMapper:
    """Builds the provider boundary object from rendered harness output only."""

    @staticmethod
    def to_provider_request(
        task_id: str,
        trace_id: str,
        harness_result: HarnessResult,
    ) -> ProviderRequest:
        params = ProviderRequestMapper._scrub(harness_result.params)
        metadata = ProviderRequestMapper._scrub(harness_result.metadata)
        if not isinstance(params, dict):
            params = {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata.setdefault("harness_version", harness_result.profile.version)
        metadata.setdefault("model_version", harness_result.profile.model_version)
        metadata.setdefault("provider", harness_result.profile.provider)

        # The vendor-bound prompt is selected by the orchestration layer. The
        # harness-rendered text is internal metadata and must not silently
        # replace the user's prompt.
        vendor_prompt = (
            harness_result.vendor_prompt or harness_result.rendered_prompt
        )
        return ProviderRequest(
            task_id=task_id,
            trace_id=trace_id,
            provider=harness_result.profile.provider,
            model=harness_result.profile.model_version,
            prompt=vendor_prompt,
            params=params,
            metadata=metadata,
        )

    @classmethod
    def _scrub(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: cls._scrub(item)
                for key, item in value.items()
                if str(key).casefold() not in {"raw_prompt", "rawprompt"}
            }
        if isinstance(value, list):
            return [cls._scrub(item) for item in value]
        if isinstance(value, tuple):
            return [cls._scrub(item) for item in value]
        return deepcopy(value)
