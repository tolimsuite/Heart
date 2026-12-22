CREATE TABLE IF NOT EXISTS quota_limit (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '',
    max_calls INTEGER NOT NULL,
    max_tokens INTEGER NOT NULL,
    max_duration_ms INTEGER NOT NULL,
    max_cost_amount DOUBLE PRECISION NOT NULL DEFAULT -1,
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
    cost_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'reserved',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_quota_reservation_active
    ON quota_reservation(tenant_id, status, expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('017_quota_reservations', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
