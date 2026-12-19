-- V4-2 additive migration: event bus, consumer receipts, DLQ, webhooks, canvas sync.
-- Repeatable; all columns have defaults/nullable; SQLite/PG compatible.
CREATE TABLE IF NOT EXISTS event_store (
    id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
    event_version TEXT NOT NULL DEFAULT '1', tenant_id TEXT NOT NULL,
    user_id TEXT, project_id TEXT, canvas_id TEXT, task_id TEXT, trace_id TEXT,
    timestamp TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT, source TEXT, status TEXT NOT NULL DEFAULT 'stored',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_store_tenant ON event_store(tenant_id, created_at);
CREATE INDEX IF NOT EXISTS idx_event_store_type ON event_store(tenant_id, event_type, created_at);
CREATE TABLE IF NOT EXISTS event_consumer_receipt (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, consumer_name TEXT NOT NULL,
    event_id TEXT NOT NULL, event_type TEXT, status TEXT NOT NULL DEFAULT 'processed',
    attempt INTEGER NOT NULL DEFAULT 1, error TEXT, processed_at TEXT,
    created_at TEXT NOT NULL, UNIQUE (consumer_name, event_id)
);
CREATE TABLE IF NOT EXISTS event_dlq (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, event_id TEXT, event_type TEXT,
    consumer_name TEXT, reason TEXT, trace_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}', attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open', replay_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_dlq_tenant ON event_dlq(tenant_id, created_at);
CREATE TABLE IF NOT EXISTS webhook_subscription (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, url TEXT NOT NULL,
    event_types_json TEXT NOT NULL DEFAULT '[]', secret_ref TEXT,
    status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_webhook_subscription_tenant ON webhook_subscription(tenant_id, status);
CREATE TABLE IF NOT EXISTS event_delivery (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, event_id TEXT NOT NULL,
    subscription_id TEXT NOT NULL, event_type TEXT, url TEXT,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    response_status INTEGER, error TEXT, duration_ms INTEGER NOT NULL DEFAULT 0,
    signature_present INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_delivery_tenant ON event_delivery(tenant_id, created_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('008_v4_2_events_webhooks_canvas', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
CREATE TABLE IF NOT EXISTS canvas_node_status (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, canvas_id TEXT NOT NULL,
    project_id TEXT, node_id TEXT NOT NULL, task_id TEXT, node_type TEXT,
    status TEXT NOT NULL, event_type TEXT, updated_at TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (tenant_id, canvas_id, node_id)
);
