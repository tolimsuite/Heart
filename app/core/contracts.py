from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.domain.models.model_registry import ModelEntry


# Transport-level guardrail only. The authoritative per-model prompt limit is
# the selected capability binding's ``maxPromptCharacters`` (validated by the
# orchestration layer and again at the provider boundary).
MAX_RAW_PROMPT_CHARS = 100_000


class GenerationTaskRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    project_id: str | None = "project_demo"
    canvas_id: str | None = "canvas_demo"
    raw_prompt: str = Field(min_length=1, max_length=MAX_RAW_PROMPT_CHARS)
    product: str = "seedance_mock"
    model: str | None = None
    route_key: str | None = None
    duration_ms: int | None = Field(default=None, ge=1000, le=60_000)
    aspect_ratio: str | None = None
    audio: dict[str, Any] | None = None
    subtitles: dict[str, Any] | None = None
    references: list[Any] | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    capability_code: str | None = None
    binding_code: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    async_mode: bool = False

    @field_validator("raw_prompt")
    @classmethod
    def raw_prompt_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("raw_prompt must not be blank")
        return value.strip()


class VideoCreateRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    uri: str = Field(min_length=1)
    filename: str | None = None
    mime_type: str = "video/mp4"
    size_bytes: int | None = Field(default=None, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DecomposeTaskRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    video_id: str
    parent_task_id: str | None = None
    depth: int | None = Field(default=None, ge=0, le=20)
    pipeline_version: str = "video-pipeline-v1"
    scope_json: dict[str, Any] = Field(default_factory=dict)
    trigger_type: str = "initial"
    idempotency_key: str | None = None
    rerun: bool = False
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("trigger_type")
    @classmethod
    def valid_trigger(cls, value: str) -> str:
        allowed = {"initial", "rerun", "incremental", "manual", "recursive"}
        if value not in allowed:
            raise ValueError(f"trigger_type must be one of {sorted(allowed)}")
        return value


class MemorySearchRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    query: str = Field(min_length=1)
    project_id: str | None = None
    canvas_id: str | None = None
    scope: str | None = None
    memory_types: list[str] | None = None
    top_k: int = Field(default=5, ge=1, le=50)
    # V3 optional temporal filters (backward compatible additions).
    valid_time: dict[str, Any] | list[Any] | str | None = None
    transaction_time: dict[str, Any] | list[Any] | str | None = None
    time_range: dict[str, Any] | list[Any] | str | None = None
    include_history: bool = False
    entity_name: str | None = None
    entity_type: str | None = None
    relation_type: str | None = None
    modality: str | None = None


class MemoryWriteRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    project_id: str | None = None
    canvas_id: str | None = None
    memory_type: str | None = None
    scope: str = "project"
    title: str | None = None
    content: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    source_type: str | None = None
    source_id: str | None = None
    file_sha256: str | None = None
    modality: str | None = None
    asset_type: str | None = None
    asset_uri: str | None = None
    artifact_id: str | None = None
    entity_names: list[str] | None = None
    relations: list[dict[str, Any]] | None = None


class MemoryUpdateRequest(BaseModel):
    content: str = Field(min_length=1)
    tenant_id: str = "tenant_demo"


class MemoryRevokeRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    task_id: str | None = None
    batch_id: str | None = None


class DedupReviewRequest(BaseModel):
    relation_id: str
    decision: str
    note: str | None = None

    @field_validator("decision")
    @classmethod
    def valid_decision(cls, value: str) -> str:
        if value not in {"keep", "duplicate"}:
            raise ValueError("decision must be keep or duplicate")
        return value


class MemoryFeedbackRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    user_id: str = "user_demo"
    task_id: str
    memory_id: str | None = None
    feedback: str
    detail: dict[str, Any] = Field(default_factory=dict)

    @field_validator("feedback")
    @classmethod
    def valid_feedback(cls, value: str) -> str:
        if value not in {"adopted", "corrected", "rejected"}:
            raise ValueError("feedback must be adopted, corrected or rejected")
        return value


class OfflineEvalRunRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    dataset_path: str | None = None
    cases: list[dict[str, Any]] | None = None
    pipeline_version: str | None = None
    harness_version: str | None = None
    model_version: str | None = None
    prompt_template_version: str | None = None
    quality_gate_version: str | None = None
    threshold_config: dict[str, Any] | None = None
    backend: str | None = None


class QualityReviewDecisionRequest(BaseModel):
    tenant_id: str = "tenant_demo"
    kind: str | None = None
    review_kind: str | None = None
    item_id: str | None = None
    review_id: str | None = None
    id: str | None = None
    decision: str
    reviewer: str = "human_reviewer"
    reason: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class CalibrationApplyRequest(BaseModel):
    tenant_id: str | None = None
    calibration_id: str | None = None
    suggestion_id: str | None = None
    reviewer: str = "human_reviewer"
    parameters: list[str] | None = None


class ApiKeyCreateRequest(BaseModel):
    tenant_id: str | None = None
    user_id: str | None = None
    name: str = ""
    role: str = "viewer"
    scopes: list[str] | None = None
    expires_at: str | None = None


class WebhookSubscriptionCreateRequest(BaseModel):
    tenant_id: str | None = None
    url: str
    event_types: list[str] = Field(default_factory=list)
    secret_ref: str | None = None
    status: str = "active"


class DeletionRequestCreate(BaseModel):
    tenant_id: str | None = None
    user_id: str | None = None
    project_id: str | None = None
    memory_id: str | None = None
    video_id: str | None = None
    task_id: str | None = None
    mode: str = "soft"
    reason: str | None = None


class RetentionRunRequest(BaseModel):
    tenant_id: str | None = None
    days: int | None = None
    dry_run: bool = True


class VirusScanRequest(BaseModel):
    content: str | None = None
    filename: str | None = None


class StreamScanRequest(BaseModel):
    text: str | None = None
    chunks: list[str] | None = None
    chunk_size: int | None = None
    chunk_type: str = "text"


class PolicyValidateRequest(BaseModel):
    tenant_id: str | None = None
    version: str | None = None
    config: dict[str, Any] | None = None
    context: dict[str, Any] | None = None


class PolicyActivateRequest(BaseModel):
    tenant_id: str | None = None
    scope: str | None = None
    version: str | None = None
    config: dict[str, Any] | None = None
    reason: str | None = None
    dry_run: bool = False
    force: bool = False


class PolicyRollbackRequest(BaseModel):
    tenant_id: str | None = None
    scope: str | None = None
    version: str | None = None
    reason: str | None = None
    force: bool = False


class StorageTieringRunRequest(BaseModel):
    tenant_id: str | None = None
    days: int | None = None
    dry_run: bool = True


class StorageArchiveActionRequest(BaseModel):
    tenant_id: str | None = None
    source_table: str
    source_id: str


class ScheduledJobRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    job_type: str = Field(min_length=1, max_length=120)
    interval_seconds: float = Field(default=0, ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)
    run_at: str | None = None
    enabled: bool = True
    max_attempts: int = Field(default=3, ge=1, le=20)


class KnowledgeGraphEntityRequest(BaseModel):
    tenant_id: str | None = None
    name: str
    entity_type: str = "thing"
    description: str = ""
    properties: dict[str, Any] = Field(default_factory=dict)
    project_id: str | None = None
    canvas_id: str | None = None
    memory_id: str | None = None


class KnowledgeGraphRelationRequest(BaseModel):
    tenant_id: str | None = None
    source_entity_id: str | None = None
    target_entity_id: str | None = None
    source: str | None = None
    target: str | None = None
    relation_type: str = "related_to"
    weight: float = 1.0
    properties: dict[str, Any] = Field(default_factory=dict)
    memory_id: str | None = None


class AdminArtifactReconcileRequest(BaseModel):
    tenant_id: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=500, ge=1, le=5000)
    repair_metadata: bool = False


class AdminProviderCredentialUpsert(BaseModel):
    provider: str = Field(min_length=1, max_length=64)
    secret_reference: str = Field(min_length=4, max_length=512)


class ModelRegistryUpdateRequest(BaseModel):
    expected_revision: int = Field(ge=0)
    model: ModelEntry


class ModelRegistryStatusRequest(BaseModel):
    status: str = Field(min_length=1, max_length=32)
    expected_revision: int | None = Field(default=None, ge=0)


class ModelRegistryEntrySummary(BaseModel):
    route_key: str
    provider: str
    vendor: str | None = None
    model_name: str
    display_name: str | None = None
    modality: str | None = None
    task: str | None = None
    status: str
    enabled: bool
    revision: int
    source: str
    capability_count: int
    updated_by: str | None = None
    updated_at: str | None = None


class ModelRegistryListResponse(BaseModel):
    items: list[ModelRegistryEntrySummary]
    count: int
    total: int
    page: int
    page_size: int
    pages: int


class ModelRegistryDetailResponse(BaseModel):
    model: ModelEntry
    route_key: str
    revision: int
    source: str
    enabled: bool
    overridden: bool
    created_by: str | None = None
    updated_by: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ModelRegistryValidationIssue(BaseModel):
    path: str
    message: str
    code: str


class ModelRegistryValidationResponse(BaseModel):
    valid: bool
    mode: str
    normalized: ModelEntry | None = None
    errors: list[ModelRegistryValidationIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ModelRegistryReloadResponse(BaseModel):
    reloaded: bool
    registry_version: str
    base_count: int
    override_count: int
    effective_count: int
    source: str
    degraded: bool
    refreshed_at: str


class ModelRegistryDeleteResponse(BaseModel):
    deleted: bool
    route_key: str
    previous_revision: int
    reverted_to: str


class ModelRegistryAuditItem(BaseModel):
    id: str
    created_at: str
    actor: str
    action: str
    route_key: str | None = None
    revision: int | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class ModelRegistryAuditListResponse(BaseModel):
    items: list[ModelRegistryAuditItem]
    total: int
    page: int
    page_size: int
    count: int
