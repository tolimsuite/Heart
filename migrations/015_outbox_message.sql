CREATE TABLE IF NOT EXISTS outbox_message (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    aggregate_type TEXT,
    aggregate_id TEXT,
    idempotency_key TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    available_at TEXT,
    lease_owner TEXT,
    lease_expires_at TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_message_idempotency
    ON outbox_message(tenant_id, topic, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_outbox_message_claim
    ON outbox_message(status, available_at, lease_expires_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('015_outbox_message', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
