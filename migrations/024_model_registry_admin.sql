CREATE TABLE IF NOT EXISTS model_registry_override (
    route_key TEXT PRIMARY KEY,
    payload_json JSONB NOT NULL,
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

INSERT INTO schema_migration (version, applied_at)
VALUES ('024_model_registry_admin', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
