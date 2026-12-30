#!/usr/bin/env bash
set -euo pipefail

issuer="${BRAINID_OIDC_ISSUER:-}"
issuer="${issuer//$'\r'/}"
issuer="${issuer#"${issuer%%[![:space:]]*}"}"
issuer="${issuer%"${issuer##*[![:space:]]}"}"

if [[ -z "$issuer" ]]; then
  echo "[oidc-loopback] BRAINID_OIDC_ISSUER is empty; loopback forwarder disabled"
  exit 0
fi

if [[ ! "$issuer" =~ ^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]+) ]]; then
  echo "[oidc-loopback] BRAINID_OIDC_ISSUER is not a valid URL; loopback forwarder disabled" >&2
  exit 0
fi

scheme="${BASH_REMATCH[1],,}"
authority="${BASH_REMATCH[2]}"
host_port="${authority##*@}"

if [[ "$host_port" =~ ^\[([0-9A-Fa-f:]+)\](:([0-9]+))?$ ]]; then
  host="${BASH_REMATCH[1]}"
  port="${BASH_REMATCH[3]:-}"
elif [[ "$host_port" =~ ^([^:]+)(:([0-9]+))?$ ]]; then
  host="${BASH_REMATCH[1]}"
  port="${BASH_REMATCH[3]:-}"
else
  echo "[oidc-loopback] BRAINID_OIDC_ISSUER has an invalid host; loopback forwarder disabled" >&2
  exit 0
fi

host="${host,,}"
if [[ "$host" != "127.0.0.1" && "$host" != "localhost" ]]; then
  echo "[oidc-loopback] issuer host is not loopback; loopback forwarder disabled"
  exit 0
fi

if [[ -z "$port" ]]; then
  if [[ "$scheme" == "https" ]]; then
    port="443"
  else
    port="80"
  fi
fi

if [[ ! "$port" =~ ^[1-9][0-9]{0,4}$ ]] || (( 10#$port > 65535 )); then
  echo "[oidc-loopback] issuer port is invalid: $port" >&2
  exit 1
fi

target="${HEART_OIDC_LOOPBACK_TARGET:-host.docker.internal}"
target="${target//$'\r'/}"
target="${target#"${target%%[![:space:]]*}"}"
target="${target%"${target##*[![:space:]]}"}"
if [[ -z "$target" ]]; then
  target="host.docker.internal"
fi

if [[ ! "$target" =~ ^[A-Za-z0-9._:-]+$ ]]; then
  echo "[oidc-loopback] HEART_OIDC_LOOPBACK_TARGET is invalid" >&2
  exit 1
fi

if ! command -v socat >/dev/null 2>&1; then
  echo "[oidc-loopback] socat is not installed" >&2
  exit 1
fi

echo "[oidc-loopback] forwarding 127.0.0.1:${port} to ${target}:${port}"
exec socat TCP-LISTEN:${port},bind=127.0.0.1,reuseaddr,fork TCP:${target}:${port}
