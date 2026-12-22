"""V4-3 optional virus scan placeholder (mock / lazy ClamAV)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

_EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class VirusScanService:
    def __init__(self, settings: Any, *, audit: Any | None = None, metrics: Any | None = None) -> None:
        self.settings = settings
        self.audit = audit
        self.metrics = metrics

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "virus_scan_enabled", False))

    @property
    def backend(self) -> str:
        return str(getattr(self.settings, "virus_scan_backend", "mock") or "mock").strip().casefold()

    def _audit(self, action: str, tenant_id: str | None, detail: dict[str, Any]) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(
                action,
                tenant_id=tenant_id or "unknown",
                user_id="virus-scan",
                trace_id="virus-scan",
                resource_type="virus_scan",
                resource_id=str(detail.get("filename") or ""),
                status="warning" if action.endswith(("infected", "degraded", "unscanned")) else "ok",
                detail=detail,
            )
        except Exception:
            pass
        if self.metrics is not None:
            try:
                self.metrics.incr(action.replace(".", "_"))
            except Exception:
                pass

    def scan(
        self,
        content: Any = None,
        *,
        filename: str | None = None,
        path: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        base = {
            "enabled": self.enabled,
            "backend": self.backend,
            "filename": filename,
            "scanned": False,
            "degraded": False,
            "allowed": True,
            "status": "skipped" if not self.enabled else "unscanned",
            "reason": "disabled" if not self.enabled else None,
        }
        if not self.enabled:
            return base
        data = b""
        if path:
            try:
                data = Path(path).read_bytes()
            except Exception:
                data = b""
        if data == b"" and content is not None:
            data = content if isinstance(content, bytes) else str(content).encode("utf-8")
        if _EICAR in data or _EICAR.decode("latin-1") in data.decode("utf-8", "ignore"):
            result = {
                **base,
                "allowed": False,
                "status": "infected",
                "scanned": True,
                "reason": "signature:eicar",
            }
            self._audit("virus.scan.infected", tenant_id, {"status": "infected", "backend": self.backend, "filename": filename})
            return result
        if self.backend == "mock":
            result = {
                **base,
                "allowed": False,
                "status": "unscanned",
                "scanned": False,
                "degraded": True,
                "reason": "mock_placeholder",
            }
            self._audit("virus.scan.unscanned", tenant_id, {"status": "unscanned", "backend": "mock", "reason": "mock_placeholder"})
            return result
        if self.backend == "clamav":
            host = getattr(self.settings, "clamav_host", None)
            port = getattr(self.settings, "clamav_port", None)
            if not host or not port:
                result = {**base, "allowed": False, "status": "unscanned", "degraded": True, "reason": "missing_config:clamav"}
                self._audit("virus.scan.degraded", tenant_id, {"status": "unscanned", "backend": "clamav", "reason": "missing_config:clamav"})
                return result
            try:
                import clamd  # type: ignore  # lazy optional dependency

                scanner = clamd.ClamdNetworkSocket(host=str(host), port=int(port), timeout=2)
                verdict = scanner.instream(data)
                raw = verdict.get("stream") if isinstance(verdict, dict) else verdict
                status_text = str(raw[0] if isinstance(raw, tuple) else raw or "").lower()
                if "found" in status_text:
                    result = {**base, "allowed": False, "status": "infected", "scanned": True, "reason": "clamav_detected"}
                    self._audit("virus.scan.infected", tenant_id, {"status": "infected", "backend": "clamav", "filename": filename})
                    return result
                return {**base, "allowed": True, "status": "clean", "scanned": True, "degraded": False, "reason": None}
            except Exception as exc:
                result = {**base, "allowed": False, "status": "unscanned", "degraded": True, "reason": f"clamav_unavailable:{type(exc).__name__}"}
                self._audit("virus.scan.degraded", tenant_id, {"status": "unscanned", "backend": "clamav", "reason": result["reason"]})
                return result
        result = {**base, "allowed": False, "status": "unscanned", "degraded": True, "reason": f"unsupported_virus_scan_backend:{self.backend}"}
        self._audit("virus.scan.degraded", tenant_id, {"status": "unscanned", "backend": self.backend, "reason": result["reason"]})
        return result


__all__ = ["VirusScanService"]
