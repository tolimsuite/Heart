-- V4-3 additive migration: AIGC provenance, deletion requests and retention runs.
-- Repeatable; SQLite/PG compatible; all columns have defaults or are nullable.
CREATE TABLE IF NOT EXISTS aigc_provenance (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, task_id TEXT, artifact_id TEXT,
    content_hash TEXT, provider TEXT, model TEXT, harness_version TEXT,
    memory_refs_json TEXT NOT NULL DEFAULT '[]', watermark_mode TEXT,
    watermark_json TEXT NOT NULL DEFAULT '{}', aigc_label TEXT NOT NULL DEFAULT 'AIGC',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_aigc_provenance_tenant ON aigc_provenance(tenant_id, task_id, content_hash);
CREATE TABLE IF NOT EXISTS compliance_deletion_request (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, requested_by TEXT,
    scope_json TEXT NOT NULL DEFAULT '{}', mode TEXT NOT NULL DEFAULT 'soft',
    status TEXT NOT NULL DEFAULT 'completed', result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL, completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_compliance_deletion_tenant ON compliance_deletion_request(tenant_id, created_at);

INSERT INTO schema_migration (version, applied_at)
VALUES ('009_v4_3_compliance_security', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
CREATE TABLE IF NOT EXISTS data_retention_run (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, days INTEGER NOT NULL DEFAULT 90,
    dry_run INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'completed',
    counts_json TEXT NOT NULL DEFAULT '{}', requested_by TEXT, created_at TEXT NOT NULL
);
