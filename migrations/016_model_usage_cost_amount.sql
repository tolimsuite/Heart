ALTER TABLE model_usage ADD COLUMN IF NOT EXISTS cost_amount DOUBLE PRECISION NOT NULL DEFAULT 0;

INSERT INTO schema_migration (version, applied_at)
VALUES ('016_model_usage_cost_amount', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
