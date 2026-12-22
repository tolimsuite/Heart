-- Durable delivery state for active operational alert notifications.
CREATE TABLE IF NOT EXISTS alert_notification (
    alert_code TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    first_detected_at TEXT NOT NULL,
    last_detected_at TEXT NOT NULL,
    last_attempt_at TEXT,
    last_success_at TEXT,
    next_attempt_at TEXT,
    updated_at TEXT NOT NULL
);

INSERT INTO schema_migration (version, applied_at)
VALUES ('021_alert_notification', (CURRENT_TIMESTAMP::text))
ON CONFLICT (version) DO NOTHING;
