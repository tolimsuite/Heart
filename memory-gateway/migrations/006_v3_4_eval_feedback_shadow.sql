-- V3-4 additive tables: offline eval, calibration, human review feedback, shadow eval.
-- Repeatable and PostgreSQL/SQLite-compatible additive changes; no required-field changes.
ALTER TABLE quality_evaluation ADD COLUMN IF NOT EXISTS reviewed_decision TEXT;
ALTER TABLE quality_evaluation ADD COLUMN IF NOT EXISTS review_note TEXT;
ALTER TABLE quality_evaluation ADD COLUMN IF NOT EXISTS reviewed_by TEXT;
ALTER TABLE quality_evaluation ADD COLUMN IF NOT EXISTS reviewed_at TEXT;

CREATE TABLE IF NOT EXISTS offline_eval_run (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'succeeded',
    requested_backend TEXT NOT NULL DEFAULT 'mock', backend TEXT NOT NULL DEFAULT 'mock',
    degraded INTEGER NOT NULL DEFAULT 0, degradation_reason TEXT,
    pipeline_version TEXT, harness_version TEXT, model_version TEXT,
    prompt_template_version TEXT, quality_gate_version TEXT,
    threshold_config_json TEXT NOT NULL DEFAULT '{}', dataset_path TEXT, dataset_hash TEXT,
    case_count INTEGER NOT NULL DEFAULT 0, metrics_json TEXT NOT NULL DEFAULT '{}',
    details_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_eval_run_tenant ON offline_eval_run(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS offline_eval_sample (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, run_id TEXT, case_id TEXT, task_id TEXT,
    source_type TEXT, input_json TEXT NOT NULL DEFAULT '{}', expected_json TEXT NOT NULL DEFAULT '{}',
    actual_json TEXT NOT NULL DEFAULT '{}', label TEXT, label_source TEXT, reviewer TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_eval_sample_tenant ON offline_eval_sample(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS threshold_calibration (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'suggested',
    sample_count INTEGER NOT NULL DEFAULT 0, baseline_json TEXT NOT NULL DEFAULT '{}',
    suggested_json TEXT NOT NULL DEFAULT '{}', expected_impact_json TEXT NOT NULL DEFAULT '{}',
    applied_json TEXT NOT NULL DEFAULT '{}', applied_at TEXT, applied_by TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_threshold_calibration_tenant ON threshold_calibration(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS threshold_config (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
    source_calibration_id TEXT, status TEXT NOT NULL DEFAULT 'active', applied_by TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS human_review_action (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, review_kind TEXT NOT NULL, item_id TEXT NOT NULL,
    task_id TEXT, reviewer TEXT NOT NULL, previous_decision TEXT, new_decision TEXT NOT NULL,
    reason TEXT, detail_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_human_review_action_tenant ON human_review_action(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS failure_mode_stat (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, failure_mode TEXT NOT NULL, retry_action TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0, last_review_id TEXT, updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, failure_mode)
);
CREATE TABLE IF NOT EXISTS shadow_eval_record (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, task_id TEXT NOT NULL, task_type TEXT, trace_id TEXT,
    reason TEXT, sample_bucket REAL, primary_decision TEXT, shadow_decision TEXT, shadow_score REAL,
    primary_harness_version TEXT, candidate_harness_version TEXT, primary_model TEXT, candidate_model TEXT,
    result_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_eval_record_tenant ON shadow_eval_record(tenant_id, created_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('006_v3_4_eval_feedback_shadow', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
