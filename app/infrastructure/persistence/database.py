from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS tenant (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user (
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
    harness_selection_json TEXT NOT NULL DEFAULT '{}',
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
    harness_profile_id TEXT,
    harness_status TEXT,
    selection_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_harness_profile (
    id TEXT PRIMARY KEY,
    tenant_id TEXT,
    product TEXT NOT NULL,
    version TEXT NOT NULL,
    model_name TEXT,
    model_version TEXT NOT NULL,
    provider TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    param_mapping_json TEXT NOT NULL,
    negative_constraints_json TEXT NOT NULL,
    sync_rules_json TEXT NOT NULL,
    retry_policy_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    scope_type TEXT NOT NULL DEFAULT 'global',
    user_id TEXT,
    rollout_ratio REAL NOT NULL DEFAULT 1.0,
    created_at TEXT NOT NULL,
    UNIQUE (product, version)
);

CREATE TABLE IF NOT EXISTS quality_evaluation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT,
    quality_score REAL NOT NULL,
    overall_score REAL,
    modality_scores_json TEXT NOT NULL DEFAULT '{}',
    cross_modal_scores_json TEXT NOT NULL DEFAULT '{}',
    failure_modes_json TEXT NOT NULL DEFAULT '[]',
    decision TEXT NOT NULL,
    retry_action TEXT,
    human_review_required INTEGER NOT NULL DEFAULT 0,
    reviewed_decision TEXT,
    review_note TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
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
    quality_score REAL NOT NULL DEFAULT 0,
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
    importance REAL NOT NULL DEFAULT 0.5,
    confidence REAL,
    quality_score REAL NOT NULL DEFAULT 0.5,
    ttl_at TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    version INTEGER NOT NULL DEFAULT 1,
    parent_memory_id TEXT,
    source_type TEXT,
    source_id TEXT,
    duplicate_of_memory_id TEXT,
    similarity REAL,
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
    importance REAL NOT NULL DEFAULT 0.5,
    confidence REAL NOT NULL DEFAULT 0.5,
    pollution_risk REAL NOT NULL DEFAULT 0,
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
    similarity REAL NOT NULL,
    time_offset_ms INTEGER,
    source_segment_range TEXT,
    target_segment_range TEXT,
    decision TEXT NOT NULL,
    human_review_required INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS model_usage (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT '',
    project_id TEXT,
    canvas_id TEXT,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    harness_version TEXT,
    task_id TEXT,
    currency TEXT NOT NULL DEFAULT 'USD',
    token_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    cost_placeholder REAL NOT NULL DEFAULT 0,
    cost_amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_usage_tenant
    ON model_usage(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_model_usage_user
    ON model_usage(tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_model_usage_project
    ON model_usage(tenant_id, project_id, created_at);

CREATE TABLE IF NOT EXISTS offline_eval_run (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'succeeded',
    requested_backend TEXT NOT NULL DEFAULT 'mock',
    backend TEXT NOT NULL DEFAULT 'mock',
    degraded INTEGER NOT NULL DEFAULT 0,
    degradation_reason TEXT,
    pipeline_version TEXT,
    harness_version TEXT,
    model_version TEXT,
    prompt_template_version TEXT,
    quality_gate_version TEXT,
    threshold_config_json TEXT NOT NULL DEFAULT '{}',
    dataset_path TEXT,
    dataset_hash TEXT,
    case_count INTEGER NOT NULL DEFAULT 0,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    details_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_offline_eval_run_tenant
    ON offline_eval_run(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS offline_eval_sample (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    run_id TEXT,
    case_id TEXT,
    task_id TEXT,
    source_type TEXT,
    input_json TEXT NOT NULL DEFAULT '{}',
    expected_json TEXT NOT NULL DEFAULT '{}',
    actual_json TEXT NOT NULL DEFAULT '{}',
    label TEXT,
    label_source TEXT,
    reviewer TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_offline_eval_sample_tenant
    ON offline_eval_sample(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS threshold_calibration (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'suggested',
    sample_count INTEGER NOT NULL DEFAULT 0,
    baseline_json TEXT NOT NULL DEFAULT '{}',
    suggested_json TEXT NOT NULL DEFAULT '{}',
    expected_impact_json TEXT NOT NULL DEFAULT '{}',
    applied_json TEXT NOT NULL DEFAULT '{}',
    applied_at TEXT,
    applied_by TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_threshold_calibration_tenant
    ON threshold_calibration(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS threshold_config (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    source_calibration_id TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    applied_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS human_review_action (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    review_kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    task_id TEXT,
    reviewer TEXT NOT NULL,
    previous_decision TEXT,
    new_decision TEXT NOT NULL,
    reason TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_human_review_action_tenant
    ON human_review_action(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS failure_mode_stat (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    failure_mode TEXT NOT NULL,
    retry_action TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_review_id TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, failure_mode)
);

CREATE TABLE IF NOT EXISTS shadow_eval_record (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    task_type TEXT,
    trace_id TEXT,
    reason TEXT,
    sample_bucket REAL,
    primary_decision TEXT,
    shadow_decision TEXT,
    shadow_score REAL,
    primary_harness_version TEXT,
    candidate_harness_version TEXT,
    primary_model TEXT,
    candidate_model TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shadow_eval_record_tenant
    ON shadow_eval_record(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS event_store (
    id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    event_version TEXT NOT NULL DEFAULT '1',
    tenant_id TEXT NOT NULL,
    user_id TEXT,
    project_id TEXT,
    canvas_id TEXT,
    task_id TEXT,
    trace_id TEXT,
    timestamp TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'stored',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_store_tenant
    ON event_store(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_event_store_type
    ON event_store(tenant_id, event_type, created_at);

CREATE TABLE IF NOT EXISTS event_consumer_receipt (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    consumer_name TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT,
    status TEXT NOT NULL DEFAULT 'processed',
    attempt INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    processed_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (consumer_name, event_id)
);

CREATE TABLE IF NOT EXISTS event_dlq (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    event_id TEXT,
    event_type TEXT,
    consumer_name TEXT,
    reason TEXT,
    trace_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    replay_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_dlq_tenant
    ON event_dlq(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS webhook_subscription (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    url TEXT NOT NULL,
    event_types_json TEXT NOT NULL DEFAULT '[]',
    secret_ref TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_webhook_subscription_tenant
    ON webhook_subscription(tenant_id, status);

CREATE TABLE IF NOT EXISTS event_delivery (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    subscription_id TEXT NOT NULL,
    event_type TEXT,
    url TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    response_status INTEGER,
    error TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    signature_present INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_delivery_tenant
    ON event_delivery(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS canvas_node_status (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    canvas_id TEXT NOT NULL,
    project_id TEXT,
    node_id TEXT NOT NULL,
    task_id TEXT,
    node_type TEXT,
    status TEXT NOT NULL,
    event_type TEXT,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (tenant_id, canvas_id, node_id)
);

CREATE TABLE IF NOT EXISTS aigc_provenance (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    task_id TEXT,
    artifact_id TEXT,
    content_hash TEXT,
    provider TEXT,
    model TEXT,
    harness_version TEXT,
    memory_refs_json TEXT NOT NULL DEFAULT '[]',
    watermark_mode TEXT,
    watermark_json TEXT NOT NULL DEFAULT '{}',
    aigc_label TEXT NOT NULL DEFAULT 'AIGC',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_aigc_provenance_tenant
    ON aigc_provenance(tenant_id, task_id, content_hash);

CREATE TABLE IF NOT EXISTS compliance_deletion_request (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    requested_by TEXT,
    scope_json TEXT NOT NULL DEFAULT '{}',
    mode TEXT NOT NULL DEFAULT 'soft',
    status TEXT NOT NULL DEFAULT 'completed',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_compliance_deletion_tenant
    ON compliance_deletion_request(tenant_id, created_at);

CREATE TABLE IF NOT EXISTS data_retention_run (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    days INTEGER NOT NULL DEFAULT 90,
    dry_run INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'completed',
    counts_json TEXT NOT NULL DEFAULT '{}',
    requested_by TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policy_version (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT '__global__',
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'candidate',
    source TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    activated_at TEXT,
    UNIQUE (tenant_id, name, version)
);

CREATE TABLE IF NOT EXISTS policy_activation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'activate',
    from_version TEXT,
    to_version TEXT,
    actor TEXT,
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS storage_archive (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source_table TEXT NOT NULL,
    source_id TEXT NOT NULL,
    archived_json TEXT NOT NULL DEFAULT '{}',
    archive_uri TEXT,
    status TEXT NOT NULL DEFAULT 'cold',
    archived_at TEXT NOT NULL,
    UNIQUE (tenant_id, source_table, source_id)
);

CREATE TABLE IF NOT EXISTS storage_tiering_run (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    days INTEGER NOT NULL DEFAULT 30,
    dry_run INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'completed',
    counts_json TEXT NOT NULL DEFAULT '{}',
    requested_by TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kg_entity (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT 'thing',
    description TEXT NOT NULL DEFAULT '',
    properties_json TEXT NOT NULL DEFAULT '{}',
    project_id TEXT,
    canvas_id TEXT,
    memory_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, name, entity_type)
);

CREATE TABLE IF NOT EXISTS kg_relation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    properties_json TEXT NOT NULL DEFAULT '{}',
    memory_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_record (
    tenant_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    response_json TEXT,
    task_id TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, operation, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_idempotency_record_expires_at
    ON idempotency_record(expires_at);

CREATE TABLE IF NOT EXISTS task_queue_job (
    task_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 1,
    available_at TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_task_queue_job_claim
    ON task_queue_job(state, available_at, lease_expires_at);

CREATE TABLE IF NOT EXISTS oidc_login_state (
    state TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oidc_login_state_expires_at
    ON oidc_login_state(expires_at);

CREATE TABLE IF NOT EXISTS oidc_logout_session (
    session_id TEXT PRIMARY KEY,
    id_token TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oidc_logout_session_expires_at
    ON oidc_logout_session(expires_at);

CREATE TABLE IF NOT EXISTS oidc_logout_revocation (
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    revoked_before INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (kind, value)
);

CREATE INDEX IF NOT EXISTS idx_oidc_logout_revocation_expires_at
    ON oidc_logout_revocation(expires_at);

CREATE TABLE IF NOT EXISTS outbox_message (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    aggregate_type TEXT,
    aggregate_id TEXT,
    idempotency_key TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    available_at TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_message_idempotency
    ON outbox_message(tenant_id, topic, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_outbox_message_claim
    ON outbox_message(status, available_at, lease_expires_at);

CREATE TABLE IF NOT EXISTS quota_limit (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '',
    max_calls INTEGER NOT NULL,
    max_tokens INTEGER NOT NULL,
    max_duration_ms INTEGER NOT NULL,
    max_cost_amount REAL NOT NULL DEFAULT -1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quota_reservation (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT,
    task_id TEXT,
    calls INTEGER NOT NULL DEFAULT 1,
    tokens INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    cost_amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'reserved',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quota_reservation_active
    ON quota_reservation(tenant_id, status, expires_at);

CREATE TABLE IF NOT EXISTS scheduled_job (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    job_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    interval_seconds INTEGER NOT NULL DEFAULT 0,
    next_run_at TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    lease_owner TEXT,
    lease_expires_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_run_at TEXT,
    last_status TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_job_due
    ON scheduled_job(enabled, next_run_at, lease_expires_at);

CREATE TABLE IF NOT EXISTS circuit_breaker_state (
    breaker_key TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'closed',
    failure_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    opened_at REAL,
    last_failure_at REAL,
    last_success_at REAL,
    last_failure_reason TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_notification (
    alert_code TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    first_detected_at TEXT NOT NULL,
    last_detected_at TEXT NOT NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    next_attempt_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_credential (
    env_name TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    secret_reference TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT,
    rotated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_provider_credential_provider
    ON provider_credential(provider, status);

CREATE TABLE IF NOT EXISTS model_registry_override (
    route_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'admin',
    created_by TEXT,
    updated_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_registry_override_status
    ON model_registry_override(status, enabled);

CREATE TABLE IF NOT EXISTS model_registry_change_log (
    seq INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    previous_version TEXT,
    route_key TEXT NOT NULL DEFAULT '',
    change TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_registry_change_log_version
    ON model_registry_change_log(version, seq);

CREATE TABLE IF NOT EXISTS model_registry_change_state (
    route_key TEXT PRIMARY KEY,
    digest TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_registry_change (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    route_key TEXT NOT NULL,
    change_type TEXT NOT NULL,
    previous_revision INTEGER NOT NULL DEFAULT 0,
    changed_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    source TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_model_registry_change_route_revision
    ON model_registry_change(route_key, revision);

CREATE INDEX IF NOT EXISTS idx_harness_profile_product_status
    ON product_harness_profile(product, status);
CREATE INDEX IF NOT EXISTS idx_memory_item_temporal
    ON memory_item(tenant_id, status, valid_time, transaction_time);
CREATE INDEX IF NOT EXISTS idx_policy_version_lookup
    ON policy_version(tenant_id, name, status);
CREATE INDEX IF NOT EXISTS idx_storage_archive_tenant
    ON storage_archive(tenant_id, source_table);
CREATE INDEX IF NOT EXISTS idx_kg_entity_tenant ON kg_entity(tenant_id, name);
CREATE INDEX IF NOT EXISTS idx_kg_relation_tenant ON kg_relation(tenant_id, relation_type);

CREATE TABLE IF NOT EXISTS generation_pending (
    task_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_task_id TEXT NOT NULL,
    state_json TEXT NOT NULL DEFAULT '{}',
    callback_event_id TEXT,
    poll_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_generation_pending_provider_task
    ON generation_pending(provider, provider_task_id);
"""


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, "transaction_connection", None)
        if active is not None:
            yield active
            return
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._local, "transaction_connection", None)
        if active is not None:
            yield active
            return
        conn = self.connect()
        self._local.transaction_connection = conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            self._local.transaction_connection = None
            conn.close()

    def init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            self._ensure_columns(
                conn,
                "video_source",
                {"fingerprint_json": "TEXT NOT NULL DEFAULT '{}'"},
            )
            self._ensure_columns(
                conn,
                "memory_item",
                {
                    "valid_time": "TEXT",
                    "transaction_time": "TEXT",
                    "superseded_by": "TEXT",
                    "batch_id": "TEXT",
                    "confidence": "REAL",
                },
            )
            for _tier_table in (
                "task_run",
                "audit_log",
                "event_store",
                "artifact",
                "generation_task",
            ):
                self._ensure_columns(
                    conn,
                    _tier_table,
                    {"storage_tier": "TEXT NOT NULL DEFAULT 'hot'"},
                )
            self._ensure_columns(
                conn,
                "event_delivery",
                {
                    "lease_owner": "TEXT",
                    "lease_expires_at": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "model_usage",
                {
                    "canvas_id": "TEXT",
                    "harness_version": "TEXT",
                    "task_id": "TEXT",
                    "currency": "TEXT NOT NULL DEFAULT 'USD'",
                    "cost_amount": "REAL NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                conn,
                "quality_evaluation",
                {
                    "overall_score": "REAL",
                    "modality_scores_json": "TEXT NOT NULL DEFAULT '{}'",
                    "cross_modal_scores_json": "TEXT NOT NULL DEFAULT '{}'",
                    "human_review_required": "INTEGER NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                conn,
                "dedup_relation",
                {
                    "dedup_level": "TEXT",
                    "time_offset_ms": "INTEGER",
                    "source_segment_range": "TEXT",
                    "target_segment_range": "TEXT",
                    "human_review_required": "INTEGER NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                conn,
                "vector_index",
                {"created_at": "TEXT"},
            )
            self._ensure_columns(
                conn,
                "generation_task",
                {
                    "routing_json": "TEXT NOT NULL DEFAULT '{}'",
                    "quota_state_json": "TEXT NOT NULL DEFAULT '{}'",
                    "harness_selection_json": "TEXT NOT NULL DEFAULT '{}'",
                },
            )
            self._ensure_columns(
                conn,
                "prompt_enhancement_run",
                {
                    "harness_profile_id": "TEXT",
                    "harness_status": "TEXT",
                    "selection_json": "TEXT NOT NULL DEFAULT '{}'",
                },
            )
            self._ensure_columns(
                conn,
                "quality_evaluation",
                {
                    "reviewed_decision": "TEXT",
                    "review_note": "TEXT",
                    "reviewed_by": "TEXT",
                    "reviewed_at": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "product_harness_profile",
                {
                    "model_name": "TEXT",
                    "status": "TEXT NOT NULL DEFAULT 'active'",
                    "scope_type": "TEXT NOT NULL DEFAULT 'global'",
                    "user_id": "TEXT",
                    "rollout_ratio": "REAL NOT NULL DEFAULT 1.0",
                },
            )
            conn.execute(
                "UPDATE product_harness_profile SET status = 'disabled' "
                "WHERE is_active = 0 AND status = 'active'"
            )

    @staticmethod
    def _ensure_columns(
        conn: sqlite3.Connection, table: str, columns: dict[str, str]
    ) -> None:
        existing = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def execute(
        self, sql: str, params: Sequence[Any] = (), *, conn: sqlite3.Connection | None = None
    ) -> int:
        if conn is not None:
            cursor = conn.execute(sql, params)
            return int(cursor.lastrowid or 0)
        with self.connection() as own:
            cursor = own.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def execute_rowcount(
        self, sql: str, params: Sequence[Any] = (), *, conn: sqlite3.Connection | None = None
    ) -> int:
        if conn is not None:
            cursor = conn.execute(sql, params)
            return int(cursor.rowcount if cursor.rowcount is not None else 0)
        with self.connection() as own:
            cursor = own.execute(sql, params)
            return int(cursor.rowcount if cursor.rowcount is not None else 0)

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        with self.connection() as conn:
            conn.executemany(sql, rows)

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def table_names(self) -> set[str]:
        rows = self.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {row["name"] for row in rows}
