-- Provider credential references (never raw secret values) for hot-rotation.
-- The actual secret stays in the configured KMS/vault/environment source.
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

INSERT INTO schema_migration (version, applied_at)
VALUES ('020_provider_credential_references', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
