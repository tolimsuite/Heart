CREATE TABLE IF NOT EXISTS oidc_login_state (
    state TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oidc_login_state_expires_at
    ON oidc_login_state(expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('014_oidc_login_state', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
