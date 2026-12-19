-- V2-4 additive compatibility: mark suspected duplicates for human review.
-- Safe to apply multiple times (IF NOT EXISTS) and does not change V1/V2-3 semantics.
ALTER TABLE dedup_relation
    ADD COLUMN IF NOT EXISTS human_review_required INTEGER NOT NULL DEFAULT 0;

INSERT INTO schema_migration (version, applied_at)
VALUES ('003_v2_4_quality_review', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
