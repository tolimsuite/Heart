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

INSERT INTO schema_migration (version, applied_at)
VALUES ('028_oidc_logout_revocation', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
