-- V4-1 additive migration: API keys and cost attribution columns. Repeatable.
ALTER TABLE model_usage ADD COLUMN IF NOT EXISTS canvas_id TEXT;
ALTER TABLE model_usage ADD COLUMN IF NOT EXISTS harness_version TEXT;
ALTER TABLE model_usage ADD COLUMN IF NOT EXISTS task_id TEXT;
ALTER TABLE model_usage ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'USD';

CREATE TABLE IF NOT EXISTS api_key (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'viewer',
    scopes_json TEXT NOT NULL DEFAULT '[]', key_prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'active',
    expires_at TEXT, last_used_at TEXT, rotated_from TEXT, revoked_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_key_tenant ON api_key(tenant_id, status, created_at);
CREATE INDEX IF NOT EXISTS idx_api_key_hash ON api_key(key_hash);

INSERT INTO schema_migration (version, applied_at)
VALUES ('007_v4_1_tenant_security_billing', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
