-- V5-3 durable task queue: database-backed jobs, leases, retries and recovery.
-- Repeatable; PostgreSQL/SQLite-compatible additive change; no existing table changed.
CREATE TABLE IF NOT EXISTS task_queue_job (
    task_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 1,
    available_at TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_task_queue_job_claim
    ON task_queue_job(state, available_at, lease_expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('012_v5_3_durable_task_queue', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
