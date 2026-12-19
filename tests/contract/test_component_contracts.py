from __future__ import annotations

import inspect

from app.infrastructure.memory.backends import MemoryBackend, MemorySearchHit
from app.infrastructure.dedup.adapters import (
    SegmentMatch,
    TextDeduper,
    VideoFingerprint,
    VideoFingerprinter,
)
from app.capabilities.memory.memory.service import MemoryWriteEvaluation, MemoryWriteResult
from app.infrastructure.providers.base import ProviderAdapter, ProviderRequest, ProviderResponse
from app.capabilities.media.quality.gate import QualityGate, QualityResult
from app.infrastructure.vector.store import VectorStore


def test_provider_request_has_no_raw_prompt():
    fields = set(ProviderRequest.model_fields)
    assert fields == {"task_id", "trace_id", "provider", "model", "prompt", "params", "metadata"}
    assert "raw_prompt" not in fields
    assert ProviderRequest.model_config.get("extra") == "forbid"
    assert hasattr(ProviderAdapter, "invoke")
    assert {"content", "artifact_uri", "provider", "model_version", "metadata"}.issubset(
        set(ProviderResponse.model_fields)
    )


def test_memory_backend_and_search_hit_contract():
    methods = MemoryBackend.__abstractmethods__
    assert {"add", "search", "get", "update", "delete"}.issubset(methods)
    assert {"memory", "score"}.issubset(set(MemorySearchHit.model_fields))


def test_vector_store_four_methods_contract():
    methods = VectorStore.__abstractmethods__
    assert {"upsert", "search", "filter_search", "delete"}.issubset(methods)


def test_text_and_video_dedup_contracts():
    assert hasattr(TextDeduper, "compare")
    assert {"fingerprint", "compare"}.issubset(
        set(VideoFingerprinter.__abstractmethods__)
    )
    assert "detect_segment_matches" in VideoFingerprinter.__abstractmethods__
    assert {"phash", "pdq_hash", "frames", "segments", "placeholder"}.issubset(
        set(VideoFingerprint.model_fields)
    )
    assert {"offset_ms", "similarity", "query_segment_id", "candidate_segment_id"}.issubset(
        set(SegmentMatch.model_fields)
    )


def test_quality_gate_output_contract():
    assert {"evaluate", "precheck", "evaluate_decomposition", "persist"}.issubset(
        {name for name, _ in inspect.getmembers(QualityGate, callable)}
    )
    required = {
        "quality_score",
        "overall_score",
        "modality_scores",
        "cross_modal_scores",
        "failure_modes",
        "decision",
        "retry_action",
        "human_review_required",
        "details",
    }
    assert required.issubset(set(QualityResult.model_fields))


def test_write_evaluation_and_result_contract():
    required_evaluation = {
        "worth_remembering",
        "memory_type",
        "scope",
        "importance",
        "confidence",
        "ttl_at",
        "source_type",
        "pollution_risk",
        "decision",
    }
    assert required_evaluation.issubset(set(MemoryWriteEvaluation.model_fields))
    assert {"written", "memory", "evaluation", "dedup", "candidate"}.issubset(
        set(MemoryWriteResult.model_fields)
    )
