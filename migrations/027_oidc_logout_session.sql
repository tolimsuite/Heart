CREATE TABLE IF NOT EXISTS oidc_logout_session (
    session_id TEXT PRIMARY KEY,
    id_token TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oidc_logout_session_expires_at
    ON oidc_logout_session(expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('027_oidc_logout_session', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
