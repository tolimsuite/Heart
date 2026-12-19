from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TextDedupResult(BaseModel):
    similarity: float
    method: str
    decision: str
    exact: bool = False


class FrameFingerprint(BaseModel):
    frame_index: int
    timestamp_ms: int
    pdq_hash: str
    low_variance: bool = False


class SegmentFingerprint(BaseModel):
    segment_id: str
    start_ms: int
    end_ms: int
    frame_hashes: list[str] = Field(default_factory=list)
    placeholder: bool = True


class SegmentMatch(BaseModel):
    query_video_id: str
    candidate_video_id: str
    query_segment_id: str | None = None
    candidate_segment_id: str | None = None
    offset_ms: int = 0
    similarity: float = 0.0
    method: str = "pdq_frame_hash+time_offset"
    placeholder: bool = True


class VideoFingerprint(BaseModel):
    phash: str
    pdq_hash: str | None = None
    frame_count: int = 0
    low_variance_frames: int = 0
    duration_ms: int = 0
    frames: list[FrameFingerprint] = Field(default_factory=list)
    segments: list[SegmentFingerprint] = Field(default_factory=list)
    placeholder: bool = True
    backend: str = "mock"
    requested_backend: str | None = None
    degraded: bool = False
    degradation_reason: str | None = None


class DedupDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: str
    level: str
    similarity: float = 0.0
    candidate_type: str | None = None
    candidate_id: str | None = None
    duplicate_of_memory_id: str | None = None
    relation_id: str | None = None
    reasons: list[str] = Field(default_factory=list)
    human_review_required: bool = False

    def model_post_init(self, __context: Any) -> None:
        if self.decision == "suspected_duplicate":
            self.human_review_required = True
