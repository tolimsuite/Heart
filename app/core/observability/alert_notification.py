from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.capabilities.governance.compliance.url_guard import UrlGuard
from app.domain.ids import iso_after, iso_now, new_id


class _DeliveryError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason[:200]


def _pinned_target(url: str, resolved_ips: list[str]) -> tuple[str, dict[str, str], dict[str, Any]]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    if literal or not resolved_ips:
        return url, {}, {}
    ip = resolved_ips[0]
    ip_host = f"[{ip}]" if ":" in ip else ip
    port = parts.port
    target = urlunsplit(
        (parts.scheme, ip_host + (f":{port}" if port else ""), parts.path or "/", parts.query, "")
    )
    default_port = 443 if parts.scheme == "https" else 80
    host_header = host if port in (None, default_port) else f"{host}:{port}"
    extra_headers = {"Host": host_header}
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    return target, extra_headers, extensions


class AlertNotificationService:
    """Durable, signed external delivery for active operational alerts."""

    def __init__(
        self,
        db: Any,
        settings: Any,
        *,
        audit: Any | None = None,
        metrics: Any | None = None,
        http_client: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit
        self.metrics = metrics
        self.http_client = http_client
        self._guard = UrlGuard(settings)

    def _deliver(self, url: str, payload: dict[str, Any]) -> int:
        verdict = self._guard.validate(url, purpose="alert_webhook")
        if not verdict.get("allowed"):
            raise _DeliveryError("alert_target_rejected:" + str(verdict.get("reason") or "unknown"))
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "heart-alert-notifier/1"}
        secret = str(getattr(self.settings, "alert_webhook_secret", None) or "")
        if secret:
            headers["X-Heart-Alert-Signature"] = hmac.new(
                secret.encode("utf-8"), body, hashlib.sha256
            ).hexdigest()
        target, pinned_headers, extensions = _pinned_target(
            url, list(verdict.get("resolved_ips") or [])
        )
        headers.update(pinned_headers)
        timeout = max(0.1, float(getattr(self.settings, "alert_notification_timeout_ms", 5000)) / 1000.0)
        client = self.http_client
        if client is not None:
            response = client.post(target, content=body, headers=headers, timeout=timeout, extensions=extensions)
        else:
            import httpx

            with httpx.Client(timeout=timeout, follow_redirects=False) as http:
                response = http.post(target, content=body, headers=headers, extensions=extensions)
        status_code = int(getattr(response, "status_code", 0) or 0)
        if status_code < 200 or status_code >= 300:
            raise _DeliveryError(f"alert_delivery_http_{status_code}")
        return status_code

    def _row(self, code: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT * FROM alert_notification WHERE alert_code = ?", (code,)
        )
        return dict(row) if row else None

    def _save(self, code: str, fields: dict[str, Any]) -> None:
        existing = self._row(code)
        if existing is None:
            first_detected = fields.get("first_detected_at") or iso_now()
            self.db.execute(
                "INSERT INTO alert_notification (alert_code, fingerprint, status, attempts, last_error, "
                "first_detected_at, last_detected_at, last_attempt_at, last_success_at, next_attempt_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    str(fields.get("fingerprint") or ""),
                    str(fields.get("status") or "pending"),
                    int(fields.get("attempts") or 0),
                    fields.get("last_error"),
                    first_detected,
                    fields.get("last_detected_at") or first_detected,
                    fields.get("last_attempt_at"),
                    fields.get("last_success_at"),
                    fields.get("next_attempt_at"),
                    fields.get("updated_at") or iso_now(),
                ),
            )
            return
        merged = {**existing, **fields}
        self.db.execute(
            "UPDATE alert_notification SET fingerprint = ?, status = ?, attempts = ?, last_error = ?, "
            "last_detected_at = ?, last_attempt_at = ?, last_success_at = ?, next_attempt_at = ?, updated_at = ? "
            "WHERE alert_code = ?",
            (
                merged["fingerprint"],
                merged["status"],
                int(merged.get("attempts") or 0),
                merged.get("last_error"),
                merged.get("last_detected_at") or iso_now(),
                merged.get("last_attempt_at"),
                merged.get("last_success_at"),
                merged.get("next_attempt_at"),
                merged.get("updated_at") or iso_now(),
                code,
            ),
        )

    def _retry_delay_seconds(self, attempts: int) -> float:
        base_ms = max(0, int(getattr(self.settings, "alert_notification_retry_backoff_ms", 1000)))
        cooldown = max(1, int(getattr(self.settings, "alert_notification_cooldown_seconds", 300)))
        delay_ms = max(1, base_ms) * (2 ** max(0, attempts - 1))
        return min(float(cooldown), delay_ms / 1000.0)

    def _payload(self, *, event: str, alert: dict[str, Any], generated_at: str) -> dict[str, Any]:
        return {
            "schema": "heart.alert.v1",
            "event": event,
            "delivery_id": new_id("alert"),
            "generated_at": generated_at,
            "code": alert.get("code"),
            "severity": alert.get("severity"),
            "summary": alert.get("summary"),
            "value": alert.get("value"),
            "threshold": alert.get("threshold"),
            "details": alert.get("details") or {},
        }

    def dispatch(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        enabled = bool(getattr(self.settings, "alert_notifications_enabled", False))
        url = str(getattr(self.settings, "alert_webhook_url", None) or "").strip()
        if not enabled or not url:
            return {
                "enabled": False,
                "reason": "alert_notifications_disabled" if not enabled else "alert_webhook_url_missing",
                "sent": 0, "failed": 0, "skipped": 0, "resolved": 0,
            }
        alerts_block = snapshot.get("alerts") if isinstance(snapshot, dict) else {}
        alerts = list((alerts_block or {}).get("alerts") or [])
        generated_at = str((alerts_block or {}).get("generated_at") or iso_now())
        cooldown = max(1, int(getattr(self.settings, "alert_notification_cooldown_seconds", 300)))
        summary = {"enabled": True, "sent": 0, "failed": 0, "skipped": 0, "resolved": 0, "active": len(alerts)}
        active_codes: set[str] = set()
        now = iso_now()

        for alert in alerts:
            code = str(alert.get("code") or "").strip()
            if not code:
                continue
            active_codes.add(code)
            severity = str(alert.get("severity") or "warning")
            fingerprint = f"{severity}:{code}"
            existing = self._row(code)
            if (
                existing
                and existing.get("status") in {"notified", "retrying", "pending"}
                and existing.get("fingerprint") == fingerprint
                and existing.get("next_attempt_at")
                and str(existing["next_attempt_at"]) > now
            ):
                self.db.execute(
                    "UPDATE alert_notification SET last_detected_at = ?, updated_at = ? WHERE alert_code = ?",
                    (now, now, code),
                )
                summary["skipped"] += 1
                continue
            attempts = int((existing or {}).get("attempts") or 0) + 1
            payload = self._payload(event="triggered", alert=alert, generated_at=generated_at)
            try:
                self._deliver(url, payload)
            except Exception as exc:
                reason = getattr(exc, "reason", None) or type(exc).__name__
                self._save(code, {
                    "fingerprint": fingerprint, "status": "retrying", "attempts": attempts,
                    "last_error": str(reason), "last_detected_at": now,
                    "last_attempt_at": now, "next_attempt_at": iso_after(int(self._retry_delay_seconds(attempts)) + 1),
                    "updated_at": now,
                })
                summary["failed"] += 1
                self._record("failed", code, severity, attempts, str(reason))
            else:
                self._save(code, {
                    "fingerprint": fingerprint, "status": "notified", "attempts": attempts,
                    "last_error": None, "last_detected_at": now, "last_attempt_at": now,
                    "last_success_at": now, "next_attempt_at": iso_after(cooldown), "updated_at": now,
                })
                summary["sent"] += 1
                self._record("sent", code, severity, attempts, None)

        rows = self.db.fetchall(
            "SELECT * FROM alert_notification WHERE status IN ('notified', 'retrying', 'recovery_retrying')"
        )
        for row in rows:
            code = str(row["alert_code"])
            if code in active_codes:
                continue
            existing = dict(row)
            if (
                existing.get("status") == "recovery_retrying"
                and existing.get("next_attempt_at")
                and str(existing["next_attempt_at"]) > now
            ):
                summary["skipped"] += 1
                continue
            attempts = int(existing.get("attempts") or 0) + 1
            alert = {"code": code, "severity": existing.get("fingerprint", "").split(":", 1)[0]}
            payload = self._payload(event="resolved", alert=alert, generated_at=generated_at)
            try:
                self._deliver(url, payload)
            except Exception as exc:
                reason = getattr(exc, "reason", None) or type(exc).__name__
                self._save(code, {
                    "status": "recovery_retrying", "attempts": attempts, "last_error": str(reason),
                    "last_attempt_at": now, "next_attempt_at": iso_after(int(self._retry_delay_seconds(attempts)) + 1),
                    "updated_at": now,
                })
                summary["failed"] += 1
                self._record("failed", code, "recovery", attempts, str(reason))
            else:
                self._save(code, {
                    "status": "resolved", "attempts": attempts, "last_error": None,
                    "last_attempt_at": now, "last_success_at": now, "next_attempt_at": None,
                    "updated_at": now,
                })
                summary["resolved"] += 1
                self._record("resolved", code, "recovery", attempts, None)
        return summary

    def _record(self, outcome: str, code: str, severity: str, attempts: int, reason: str | None) -> None:
        if self.metrics is not None:
            try:
                self.metrics.incr("alert.notification." + outcome)
            except Exception:
                pass
        if self.audit is not None:
            try:
                self.audit.log(
                    "alert.notification." + outcome,
                    tenant_id="platform",
                    user_id="alert-notifier",
                    trace_id="alert:" + code,
                    resource_type="alert",
                    resource_id=code,
                    status="ok" if outcome != "failed" else "error",
                    detail={"severity": severity, "attempts": attempts, "reason": reason},
                )
            except Exception:
                pass


__all__ = ["AlertNotificationService"]
