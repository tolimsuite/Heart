#!/usr/bin/env bash
set -euo pipefail

upstream_host="${HEART_UPSTREAM_HOST:-127.0.0.1}"
upstream_port="${HEART_UPSTREAM_PORT:-8000}"
if [[ ! "${upstream_host}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "HEART_UPSTREAM_HOST contains unsupported characters" >&2
  exit 64
fi
if [[ ! "${upstream_port}" =~ ^[0-9]{1,5}$ ]] ||
  (( 10#${upstream_port} < 1 || 10#${upstream_port} > 65535 )); then
  echo "HEART_UPSTREAM_PORT must be a port number between 1 and 65535" >&2
  exit 64
fi
export HEART_UPSTREAM_HOST="${upstream_host}"
export HEART_UPSTREAM_PORT="${upstream_port}"

/usr/local/bin/wait-for-port.sh "${upstream_port}" 180
mkdir -p /app/run/nginx

envsubst '${HEART_UPSTREAM_HOST} ${HEART_UPSTREAM_PORT}' \
  < /etc/nginx/templates/http.conf.template > /etc/nginx/conf.d/default.conf
nginx -t
exec nginx -g 'daemon off;'
