ALTER TABLE event_delivery ADD COLUMN IF NOT EXISTS lease_owner TEXT;
ALTER TABLE event_delivery ADD COLUMN IF NOT EXISTS lease_expires_at TEXT;

INSERT INTO schema_migration (version, applied_at)
VALUES ('019_event_delivery_leases', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
