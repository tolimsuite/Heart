-- Remove the legacy V4-1 API-key capability after API-key auth/management was retired.
-- The table held only hashed key metadata and is no longer read by the application.
DROP INDEX IF EXISTS idx_api_key_hash;
DROP INDEX IF EXISTS idx_api_key_tenant;
DROP TABLE IF EXISTS api_key;

INSERT INTO schema_migration (version, applied_at)
VALUES ('013_drop_legacy_api_key', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
