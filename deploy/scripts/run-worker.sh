#!/usr/bin/env bash
set -euo pipefail

case "${HEART_ENABLE_WORKER:-false}" in
  1|true|TRUE|True|yes|YES|on|ON)
    ;;
  *)
    echo "[heart-worker] disabled (set HEART_ENABLE_WORKER=true to enable the optional worker process)"
    exit 0
    ;;
esac

/usr/local/bin/wait-for-port.sh "${HEART_UPSTREAM_PORT:-8000}" 180
echo "[heart-worker] starting optional worker process"
exec python -m app.core.worker
