-- Applied by PgVectorStore.init_schema(); requires the pgvector extension.
CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE vector_index
    ADD COLUMN IF NOT EXISTS embedding vector(96);

INSERT INTO schema_migration (version, applied_at)
VALUES ('002_v2_3_pgvector', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
