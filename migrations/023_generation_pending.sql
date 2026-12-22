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

INSERT INTO schema_migration (version, applied_at)
VALUES ('023_generation_pending', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
