#!/usr/bin/env bash
set -euo pipefail

profile="${MEMORY_GATEWAY_PROFILE:-local}"
profile_lc="$(printf '%s' "${profile}" | tr '[:upper:]' '[:lower:]')"

if [[ "${profile_lc}" == "production" || "${profile_lc}" == "prod" ]]; then
  if [[ -z "${MEMORY_GATEWAY_DB_URL:-}" ]]; then
    echo "[heart] MEMORY_GATEWAY_DB_URL is required for profile=${profile}" >&2
    exit 1
  fi
  echo "[heart] applying PostgreSQL migrations"
  if ! python /app/scripts/migrate_postgres.py --url "${MEMORY_GATEWAY_DB_URL}"; then
    echo "[heart] PostgreSQL migration failed; exiting for supervisor retry" >&2
    exit 1
  fi
else
  echo "[heart] profile=${profile}; skipping PostgreSQL migrations"
fi

exec python -m uvicorn app.core.main:app \
  --host 127.0.0.1 \
  --port 8000 \
  --proxy-headers \
  --forwarded-allow-ips=127.0.0.1 \
  --no-server-header \
  --log-level info
