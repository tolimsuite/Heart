from __future__ import annotations

from typing import Any

from app.capabilities.media.quality.gate import QualityResult


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return value
    return dict(value)


def _usage_payload(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return dict(value) if isinstance(value, dict) else {}


class ResponsePostProcessor:
    """Builds the stable caller-facing envelope for generation tasks."""

    def build(
        self,
        *,
        task_id: str,
        trace_id: str,
        enhanced_schema: Any,
        memory_refs: list[Any],
        harness_result: Any,
        provider_response: Any,
        quality: QualityResult,
        memory_write: Any | None = None,
    ) -> dict[str, Any]:
        schema = _as_dict(enhanced_schema)
        harness = _as_dict(harness_result)
        refs = [_as_dict(ref) for ref in memory_refs]
        metadata = getattr(provider_response, "metadata", {}) or {}
        degraded = bool(metadata.get("degraded"))

        if quality.decision == "fail":
            status = "failed_quality_gate"
        elif quality.decision == "suspect" or degraded:
            status = "succeeded_with_suspect"
        else:
            status = "succeeded"

        enhanced_for_response = dict(schema)
        enhanced_for_response.pop("raw_prompt", None)
        harness_metadata = harness.get("metadata", {})
        prompt_source = harness_metadata.get("prompt_source")
        raw_prompt_passthrough = prompt_source == "user_raw"
        result = {
            "content": getattr(provider_response, "content", ""),
            "artifact_uri": getattr(provider_response, "artifact_uri", ""),
            "provider": getattr(provider_response, "provider", "mock"),
            "model_version": getattr(provider_response, "model_version", ""),
            "provider_degraded": degraded,
            "provider_status": metadata.get("provider_status", "ok"),
            "usage": _usage_payload(metadata.get("usage")),
            "citations": [
                ref.get("memory_id") for ref in refs if ref.get("memory_id")
            ],
        }
        response: dict[str, Any] = {
            "task_id": task_id,
            "trace_id": trace_id,
            "status": status,
            "enhanced_prompt": enhanced_for_response,
            "memory_refs": refs,
            "quality_result": quality.model_dump(),
            "result": result,
            "harness": {
                "version": harness.get("metadata", {}).get("harness_version"),
                "model_version": harness.get("metadata", {}).get("model_version"),
                "params": harness.get("params", {}),
            },
            "provider_input": {
                "prompt_sha256": harness_metadata.get("prompt_sha256"),
                "prompt_preview": harness_metadata.get(
                    "prompt_preview", ""
                )[:360],
                "prompt_source": prompt_source,
                "prompt_enhancement_enabled": bool(
                    harness_metadata.get("prompt_enhancement_enabled")
                ),
                "raw_prompt_passthrough": raw_prompt_passthrough,
            },
        }
        if quality.decision != "pass":
            response["retry_policy"] = quality.details.get("retry_policy", {})
        if memory_write is not None:
            response["memory_write"] = _memory_write_summary(memory_write)
        return response


def _memory_write_summary(memory_write: Any) -> dict[str, Any]:
    if memory_write is None:
        return {}
    result = _as_dict(memory_write)
    memory = result.get("memory")
    evaluation = result.get("evaluation") or {}
    dedup = result.get("dedup") or {}
    candidate = result.get("candidate") or {}
    return {
        "written": result.get("written", False),
        "memory_id": (memory or {}).get("id") if isinstance(memory, dict) else None,
        "candidate_id": (candidate or {}).get("id")
        if isinstance(candidate, dict)
        else None,
        "decision": (evaluation or {}).get("decision"),
        "memory_type": (memory or {}).get("memory_type")
        if isinstance(memory, dict)
        else evaluation.get("memory_type"),
        "importance": (memory or {}).get("importance")
        if isinstance(memory, dict)
        else evaluation.get("importance"),
        "ttl_at": (memory or {}).get("ttl_at")
        if isinstance(memory, dict)
        else evaluation.get("ttl_at"),
        "dedup_decision": dedup.get("decision"),
        "dedup_relation_id": dedup.get("relation_id"),
        "skipped_reason": result.get("skipped_reason"),
    }
