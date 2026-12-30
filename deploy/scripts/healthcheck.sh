#!/usr/bin/env bash
set -euo pipefail

response="$(curl -fsS --max-time 5 http://127.0.0.1:8080/health)"
if ! grep -Eq '"service"[[:space:]]*:[[:space:]]*"heart"' <<<"${response}"; then
  echo "Heart /health response did not identify service=heart" >&2
  exit 1
fi
if grep -Eq '"degraded"[[:space:]]*:[[:space:]]*true' <<<"${response}"; then
  echo "Heart /health response reports degraded=true" >&2
  exit 1
fi
