-- V5-1 additive migration: idempotency records for generation submissions.
-- Repeatable; SQLite/PG compatible; new table only (no existing column changed).
-- Rollback: DROP INDEX IF EXISTS idx_idempotency_record_expires_at;
--           DROP TABLE IF EXISTS idempotency_record;
CREATE TABLE IF NOT EXISTS idempotency_record (
    tenant_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    response_json TEXT,
    task_id TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, operation, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_idempotency_record_expires_at
    ON idempotency_record(expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('011_v5_1_task_idempotency', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
