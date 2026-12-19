from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.ids import iso_now


WORKING_MEMORY = "working_memory"
SESSION_MEMORY = "session_memory"
USER_PROFILE = "user_profile"
PROJECT_MEMORY = "project_memory"
KNOWLEDGE_MEMORY = "knowledge_memory"
ARTIFACT_MEMORY = "artifact_memory"
NEGATIVE_MEMORY = "negative_memory"

MEMORY_TYPES: tuple[str, ...] = (
    WORKING_MEMORY,
    SESSION_MEMORY,
    USER_PROFILE,
    PROJECT_MEMORY,
    KNOWLEDGE_MEMORY,
    ARTIFACT_MEMORY,
    NEGATIVE_MEMORY,
)
IMAGE_MEMORY = "image_memory"
AUDIO_MEMORY = "audio_memory"
VIDEO_MEMORY = "video_memory"
DOCUMENT_MEMORY = "document_memory"
ENTITY_MEMORY = "entity_memory"
RELATION_MEMORY = "relation_memory"
MULTIMODAL_MEMORY_TYPES: tuple[str, ...] = (
    IMAGE_MEMORY,
    AUDIO_MEMORY,
    VIDEO_MEMORY,
    DOCUMENT_MEMORY,
    ENTITY_MEMORY,
    RELATION_MEMORY,
)
MEMORY_STATUSES: tuple[str, ...] = (
    "active",
    "duplicate",
    "suspected_duplicate",
    "superseded",
    "forgotten",
)


class MemoryItem(BaseModel):
    """Persisted memory record mirroring the ``memory_item`` table."""

    model_config = ConfigDict(extra="ignore")

    id: str
    tenant_id: str
    user_id: str
    project_id: str | None = None
    canvas_id: str | None = None
    memory_type: str = PROJECT_MEMORY
    scope: str = "project"
    title: str = ""
    content: str = ""
    content_hash: str = ""
    keywords: list[str] = Field(default_factory=list)
    embedding: list[float] = Field(default_factory=list)
    importance: float = 0.5
    confidence: float | None = None
    quality_score: float = 0.5
    ttl_at: str | None = None
    status: str = "active"
    version: int = 1
    parent_memory_id: str | None = None
    source_type: str | None = None
    source_id: str | None = None
    duplicate_of_memory_id: str | None = None
    similarity: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    batch_id: str | None = None
    valid_time: str | None = None
    transaction_time: str | None = None
    superseded_by: str | None = None
    created_at: str = Field(default_factory=iso_now)
    updated_at: str = Field(default_factory=iso_now)
    last_accessed_at: str | None = None
    access_count: int = 0


class MemoryRef(BaseModel):
    """Compact memory reference injected into prompts."""

    memory_id: str
    memory_type: str
    content: str
    score: float = 0.0
    importance: float = 0.5
    project_id: str | None = None
    canvas_id: str | None = None
    title: str = ""
    lineage: list[dict[str, Any]] = Field(default_factory=list)
    # V3 optional recall diagnostics (backward compatible additions).
    rerank_score: float | None = None
    recall_score: float | None = None
    keyword_score: float | None = None
    vector_score: float | None = None
    status: str | None = None
    valid_time: str | None = None
    transaction_time: str | None = None
    superseded_by: str | None = None
    timeline: dict[str, Any] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemorySearchHit(BaseModel):
    memory: MemoryItem
    score: float
    rerank_score: float | None = None
    keyword_score: float | None = None
    vector_score: float | None = None
