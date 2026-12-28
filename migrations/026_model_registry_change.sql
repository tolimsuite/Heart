CREATE TABLE IF NOT EXISTS model_registry_change (
    revision BIGSERIAL PRIMARY KEY,
    route_key TEXT NOT NULL,
    change_type TEXT NOT NULL,
    previous_revision INTEGER NOT NULL DEFAULT 0,
    changed_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    source TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_model_registry_change_route_revision
    ON model_registry_change(route_key, revision);

INSERT INTO schema_migration (version, applied_at)
VALUES ('026_model_registry_change', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
