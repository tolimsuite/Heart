-- Memory Gateway V2-3 PostgreSQL core schema.
-- Additive migration: all existing V1 tables/columns keep their semantics.
-- pgvector-specific DDL is applied separately by PgVectorStore.init_schema().

CREATE TABLE IF NOT EXISTS tenant (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS "user" (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenant(id),
    name TEXT NOT NULL,
    email TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS video_source (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    uri TEXT NOT NULL,
    filename TEXT,
    mime_type TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    fingerprint_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_run (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL,
    parent_task_id TEXT,
    depth INTEGER NOT NULL DEFAULT 0,
    pipeline_version TEXT,
    scope_json TEXT NOT NULL DEFAULT '{}',
    trigger_type TEXT NOT NULL DEFAULT 'initial',
    idempotency_key TEXT,
    video_id TEXT,
    input_json TEXT NOT NULL DEFAULT '{}',
    output_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE (tenant_id, task_type, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_task_run_parent ON task_run(parent_task_id);
CREATE INDEX IF NOT EXISTS idx_task_run_video ON task_run(video_id);
CREATE INDEX IF NOT EXISTS idx_task_run_status ON task_run(status);

CREATE TABLE IF NOT EXISTS generation_task (
    task_id TEXT PRIMARY KEY REFERENCES task_run(id),
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT,
    canvas_id TEXT,
    raw_prompt TEXT NOT NULL,
    enhanced_prompt_json TEXT NOT NULL,
    memory_refs_json TEXT NOT NULL DEFAULT '[]',
    harness_profile_id TEXT,
    harness_version TEXT,
    model_version TEXT,
    provider TEXT,
    quality_result_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_enhancement_run (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    raw_prompt TEXT NOT NULL,
    parsed_json TEXT NOT NULL,
    enhanced_json TEXT NOT NULL,
    harness_version TEXT,
    model_version TEXT,
    checks_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_harness_profile (
    id TEXT PRIMARY KEY,
    tenant_id TEXT,
    product TEXT NOT NULL,
    version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    provider TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    param_mapping_json TEXT NOT NULL,
    negative_constraints_json TEXT NOT NULL,
    sync_rules_json TEXT NOT NULL,
    retry_policy_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (product, version)
);

CREATE TABLE IF NOT EXISTS quality_evaluation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT,
    quality_score DOUBLE PRECISION NOT NULL,
    overall_score DOUBLE PRECISION,
    modality_scores_json TEXT NOT NULL DEFAULT '{}',
    cross_modal_scores_json TEXT NOT NULL DEFAULT '{}',
    failure_modes_json TEXT NOT NULL DEFAULT '[]',
    decision TEXT NOT NULL,
    retry_action TEXT,
    human_review_required INTEGER NOT NULL DEFAULT 0,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS video_decomposition (
    task_id TEXT PRIMARY KEY REFERENCES task_run(id),
    video_id TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS segment (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    parent_segment_id TEXT,
    segment_type TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    start_ms INTEGER NOT NULL DEFAULT 0,
    end_ms INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    entities_json TEXT NOT NULL DEFAULT '[]',
    asr_text TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    embedding_json TEXT NOT NULL DEFAULT '[]',
    quality_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ready',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_segment_video ON segment(video_id, task_id);

CREATE TABLE IF NOT EXISTS artifact (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    video_id TEXT,
    segment_id TEXT,
    artifact_type TEXT NOT NULL,
    uri TEXT NOT NULL,
    sha256 TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_artifact_task ON artifact(task_id);
CREATE INDEX IF NOT EXISTS idx_artifact_sha ON artifact(tenant_id, sha256);

CREATE TABLE IF NOT EXISTS vector_index (
    id TEXT PRIMARY KEY,
    tenant_id TEXT,
    user_id TEXT,
    project_id TEXT,
    canvas_id TEXT,
    memory_type TEXT,
    text TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_item (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT,
    canvas_id TEXT,
    memory_type TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'project',
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    keywords_json TEXT NOT NULL DEFAULT '[]',
    embedding_json TEXT NOT NULL DEFAULT '[]',
    importance DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    quality_score DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    ttl_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    version INTEGER NOT NULL DEFAULT 1,
    parent_memory_id TEXT,
    source_type TEXT,
    source_id TEXT,
    duplicate_of_memory_id TEXT,
    similarity DOUBLE PRECISION,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    batch_id TEXT,
    valid_time TEXT,
    transaction_time TEXT,
    superseded_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_accessed_at TEXT,
    access_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_memory_scope
    ON memory_item(tenant_id, user_id, project_id, canvas_id, status);
CREATE INDEX IF NOT EXISTS idx_memory_hash ON memory_item(tenant_id, content_hash);

CREATE TABLE IF NOT EXISTS memory_candidate (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT,
    canvas_id TEXT,
    memory_type TEXT,
    scope TEXT NOT NULL DEFAULT 'project',
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    keywords_json TEXT NOT NULL DEFAULT '[]',
    importance DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    pollution_risk DOUBLE PRECISION NOT NULL DEFAULT 0,
    ttl_at TEXT,
    source_type TEXT,
    source_id TEXT,
    batch_id TEXT,
    decision TEXT NOT NULL DEFAULT 'quarantine',
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    promoted_memory_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_candidate_status
    ON memory_candidate(tenant_id, status, created_at);

CREATE TABLE IF NOT EXISTS memory_write_event (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    task_id TEXT,
    batch_id TEXT,
    memory_id TEXT,
    candidate_id TEXT,
    decision TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memory_write_event_tenant
    ON memory_write_event(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS provider_callback_receipt (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    event_id TEXT NOT NULL,
    task_id TEXT,
    payload_json TEXT NOT NULL,
    signature_verified INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'accepted',
    created_at TEXT NOT NULL,
    UNIQUE (provider, event_id)
);

CREATE TABLE IF NOT EXISTS lineage (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    child_type TEXT NOT NULL,
    child_id TEXT NOT NULL,
    parent_type TEXT NOT NULL,
    parent_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    depth INTEGER NOT NULL DEFAULT 1,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lineage_child ON lineage(child_type, child_id);
CREATE INDEX IF NOT EXISTS idx_lineage_parent ON lineage(parent_type, parent_id);

CREATE TABLE IF NOT EXISTS dedup_relation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    candidate_type TEXT NOT NULL,
    candidate_id TEXT NOT NULL,
    level TEXT NOT NULL,
    dedup_level TEXT,
    similarity DOUBLE PRECISION NOT NULL,
    time_offset_ms INTEGER,
    source_segment_range TEXT,
    target_segment_range TEXT,
    decision TEXT NOT NULL,
    reviewed_decision TEXT,
    review_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dedup_source ON dedup_relation(source_type, source_id);

CREATE TABLE IF NOT EXISTS memory_feedback (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    memory_id TEXT,
    feedback TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT,
    resource_id TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_trace ON audit_log(trace_id);
CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_log(tenant_id, created_at);

-- Additive compatibility columns for databases created by the V1 schema.
ALTER TABLE video_source
    ADD COLUMN IF NOT EXISTS fingerprint_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE memory_item
    ADD COLUMN IF NOT EXISTS valid_time TEXT;
ALTER TABLE memory_item
    ADD COLUMN IF NOT EXISTS transaction_time TEXT;
ALTER TABLE memory_item
    ADD COLUMN IF NOT EXISTS superseded_by TEXT;
ALTER TABLE memory_item
    ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE quality_evaluation
    ADD COLUMN IF NOT EXISTS overall_score DOUBLE PRECISION;
ALTER TABLE quality_evaluation
    ADD COLUMN IF NOT EXISTS modality_scores_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE quality_evaluation
    ADD COLUMN IF NOT EXISTS cross_modal_scores_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE quality_evaluation
    ADD COLUMN IF NOT EXISTS human_review_required INTEGER NOT NULL DEFAULT 0;
ALTER TABLE dedup_relation
    ADD COLUMN IF NOT EXISTS dedup_level TEXT;
ALTER TABLE dedup_relation
    ADD COLUMN IF NOT EXISTS time_offset_ms INTEGER;
ALTER TABLE dedup_relation
    ADD COLUMN IF NOT EXISTS source_segment_range TEXT;
ALTER TABLE dedup_relation
    ADD COLUMN IF NOT EXISTS target_segment_range TEXT;
ALTER TABLE vector_index
    ADD COLUMN IF NOT EXISTS created_at TEXT;

CREATE TABLE IF NOT EXISTS schema_migration (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

INSERT INTO schema_migration (version, applied_at)
VALUES ('001_v2_3_postgres', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
