-- V4-4 additive migration: policy versions, storage tiering, knowledge graph.
-- Repeatable; SQLite/PG compatible; nullable/default columns only.
ALTER TABLE task_run ADD COLUMN IF NOT EXISTS storage_tier TEXT NOT NULL DEFAULT 'hot';
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS storage_tier TEXT NOT NULL DEFAULT 'hot';
ALTER TABLE event_store ADD COLUMN IF NOT EXISTS storage_tier TEXT NOT NULL DEFAULT 'hot';
ALTER TABLE artifact ADD COLUMN IF NOT EXISTS storage_tier TEXT NOT NULL DEFAULT 'hot';
ALTER TABLE generation_task ADD COLUMN IF NOT EXISTS storage_tier TEXT NOT NULL DEFAULT 'hot';

CREATE TABLE IF NOT EXISTS policy_version (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL DEFAULT '__global__',
    name TEXT NOT NULL, version TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'candidate',
    source TEXT, created_by TEXT, created_at TEXT NOT NULL, activated_at TEXT,
    UNIQUE (tenant_id, name, version)
);
CREATE TABLE IF NOT EXISTS policy_activation (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL,
    action TEXT NOT NULL DEFAULT 'activate', from_version TEXT, to_version TEXT,
    actor TEXT, reason TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS storage_archive (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, source_table TEXT NOT NULL,
    source_id TEXT NOT NULL, archived_json TEXT NOT NULL DEFAULT '{}',
    archive_uri TEXT, status TEXT NOT NULL DEFAULT 'cold',
    archived_at TEXT NOT NULL, UNIQUE (tenant_id, source_table, source_id)
);
CREATE TABLE IF NOT EXISTS storage_tiering_run (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, days INTEGER NOT NULL DEFAULT 30,
    dry_run INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'completed',
    counts_json TEXT NOT NULL DEFAULT '{}', requested_by TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kg_entity (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT 'thing', description TEXT NOT NULL DEFAULT '',
    properties_json TEXT NOT NULL DEFAULT '{}', project_id TEXT, canvas_id TEXT,
    memory_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, name, entity_type)
);
CREATE TABLE IF NOT EXISTS kg_relation (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL, relation_type TEXT NOT NULL, weight REAL NOT NULL DEFAULT 1.0,
    properties_json TEXT NOT NULL DEFAULT '{}', memory_id TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_policy_version_lookup ON policy_version(tenant_id, name, status);
CREATE INDEX IF NOT EXISTS idx_storage_archive_tenant ON storage_archive(tenant_id, source_table);
CREATE INDEX IF NOT EXISTS idx_kg_entity_tenant ON kg_entity(tenant_id, name);
CREATE INDEX IF NOT EXISTS idx_kg_relation_tenant ON kg_relation(tenant_id, relation_type);

INSERT INTO schema_migration (version, applied_at)
VALUES ('010_v4_4_policy_storage_graph', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
