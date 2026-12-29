#!/usr/bin/env bash
set -euo pipefail

port="${1:?usage: wait-for-port.sh <port> [timeout-seconds]}"
timeout_seconds="${2:-180}"
deadline=$((SECONDS + timeout_seconds))

until (exec 3<>"/dev/tcp/127.0.0.1/${port}") 2>/dev/null; do
  if (( SECONDS >= deadline )); then
    echo "timed out waiting for 127.0.0.1:${port}" >&2
    exit 1
  fi
  sleep 2
done
