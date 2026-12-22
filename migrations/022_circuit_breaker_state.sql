-- Shared circuit-breaker state for consistent routing across Heart replicas.
CREATE TABLE IF NOT EXISTS circuit_breaker_state (
    breaker_key TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'closed',
    failure_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    opened_at DOUBLE PRECISION,
    last_failure_at DOUBLE PRECISION,
    last_success_at DOUBLE PRECISION,
    last_failure_reason TEXT,
    updated_at TEXT NOT NULL
);

INSERT INTO schema_migration (version, applied_at)
VALUES ('022_circuit_breaker_state', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
