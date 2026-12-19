-- V3-1 additive compatibility: temporal memory confidence + temporal indexes.
-- Repeatable (IF NOT EXISTS); does not change V1/V2-3 columns or semantics.
ALTER TABLE memory_item
    ADD COLUMN IF NOT EXISTS confidence DOUBLE PRECISION;

CREATE INDEX IF NOT EXISTS idx_memory_item_temporal
    ON memory_item(tenant_id, status, valid_time, transaction_time);

INSERT INTO schema_migration (version, applied_at)
VALUES ('004_v3_memory_intelligence', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
