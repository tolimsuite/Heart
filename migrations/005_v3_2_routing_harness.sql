-- V3-2 additive compatibility: model routing, quota and versioned harness.
-- Repeatable (IF NOT EXISTS); does not change V1/V2/V3-1 required fields or behavior.
ALTER TABLE generation_task
    ADD COLUMN IF NOT EXISTS routing_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE generation_task
    ADD COLUMN IF NOT EXISTS quota_state_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE generation_task
    ADD COLUMN IF NOT EXISTS harness_selection_json TEXT NOT NULL DEFAULT '{}';

ALTER TABLE prompt_enhancement_run
    ADD COLUMN IF NOT EXISTS harness_profile_id TEXT;
ALTER TABLE prompt_enhancement_run
    ADD COLUMN IF NOT EXISTS harness_status TEXT;
ALTER TABLE prompt_enhancement_run
    ADD COLUMN IF NOT EXISTS selection_json TEXT NOT NULL DEFAULT '{}';

ALTER TABLE product_harness_profile
    ADD COLUMN IF NOT EXISTS model_name TEXT;
ALTER TABLE product_harness_profile
    ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
ALTER TABLE product_harness_profile
    ADD COLUMN IF NOT EXISTS scope_type TEXT NOT NULL DEFAULT 'global';
ALTER TABLE product_harness_profile
    ADD COLUMN IF NOT EXISTS user_id TEXT;
ALTER TABLE product_harness_profile
    ADD COLUMN IF NOT EXISTS rollout_ratio DOUBLE PRECISION NOT NULL DEFAULT 1.0;

UPDATE product_harness_profile
   SET status = 'disabled', is_active = 0
 WHERE is_active = 0 AND status = 'active';

CREATE INDEX IF NOT EXISTS idx_harness_profile_product_status
    ON product_harness_profile(product, status);

CREATE TABLE IF NOT EXISTS model_usage (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT '',
    project_id TEXT,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    token_count INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    cost_placeholder DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_usage_tenant
    ON model_usage(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_model_usage_user
    ON model_usage(tenant_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_model_usage_project
    ON model_usage(tenant_id, project_id, created_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('005_v3_2_routing_harness', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
