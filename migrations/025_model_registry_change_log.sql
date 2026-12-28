CREATE TABLE IF NOT EXISTS model_registry_change_log (
    seq INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    previous_version TEXT,
    route_key TEXT NOT NULL DEFAULT '',
    change TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_registry_change_log_version
    ON model_registry_change_log(version, seq);

CREATE TABLE IF NOT EXISTS model_registry_change_state (
    route_key TEXT PRIMARY KEY,
    digest TEXT NOT NULL
);

INSERT INTO schema_migration (version, applied_at)
VALUES ('025_model_registry_change_log', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
