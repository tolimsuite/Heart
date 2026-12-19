"""V4-3 URL fetch guard (SSRF placeholder) for webhooks and video URLs."""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit


class UrlGuard:
    def __init__(self, settings: Any | None = None) -> None:
        self.settings = settings
        self.enabled = bool(getattr(settings, "url_fetch_guard_enabled", True)) if settings is not None else True

    def _allow_localhost(self) -> bool:
        if self.settings is None:
            return True
        return bool(getattr(self.settings, "url_fetch_allow_localhost", True))

    def _allowed_hosts(self) -> set[str]:
        raw = getattr(self.settings, "url_fetch_allowed_hosts", None) if self.settings is not None else None
        return {item.strip().casefold() for item in str(raw or "").split(",") if item.strip()}

    @staticmethod
    def _result(allowed: bool, *, host: str | None = None, scheme: str | None = None, reason: str | None = None, guard_enabled: bool = True) -> dict[str, Any]:
        return {
            "allowed": allowed,
            "guard_enabled": guard_enabled,
            "host": host,
            "scheme": scheme,
            "reason": reason,
            "protocol_whitelist": ["http", "https"],
            "redirect_limit": 3,
        }

    def validate(self, url: str, *, purpose: str = "webhook") -> dict[str, Any]:
        value = str(url or "").strip()
        if not self.enabled:
            return self._result(True, reason="guard_disabled", guard_enabled=False)
        try:
            parts = urlsplit(value)
        except Exception:
            return self._result(False, reason="invalid_url")
        scheme = (parts.scheme or "").casefold()
        host = (parts.hostname or "").strip().strip("[]").casefold()
        if scheme not in {"http", "https"}:
            return self._result(False, host=host, scheme=scheme, reason="protocol_not_allowed")
        if not host:
            return self._result(False, host=host, scheme=scheme, reason="missing_host")
        if host in self._allowed_hosts():
            return self._result(True, host=host, scheme=scheme)
        blocked_names = {
            "metadata.google.internal",
            "metadata",
            "instance-data",
            "kubernetes.default.svc",
            "169.254.169.254",
            "fd00:ec2::254",
        }
        if host in blocked_names or host.endswith(".internal") or host.endswith(".local"):
            return self._result(False, host=host, scheme=scheme, reason="metadata_or_internal_host")
        is_localhost = host == "localhost" or host.endswith(".localhost")
        if is_localhost:
            if self._allow_localhost():
                return self._result(True, host=host, scheme=scheme)
            return self._result(False, host=host, scheme=scheme, reason="loopback_not_whitelisted")
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            # Hostnames are allowed; DNS resolution/rebinding protection is a
            # deployment-level placeholder. Literal private/metadata IPs blocked.
            return self._result(True, host=host, scheme=scheme)
        if addr.is_loopback:
            if self._allow_localhost():
                return self._result(True, host=host, scheme=scheme)
            return self._result(False, host=host, scheme=scheme, reason="loopback_not_whitelisted")
        if addr.is_link_local or addr.is_multicast or addr.is_reserved or addr.is_unspecified:
            return self._result(False, host=host, scheme=scheme, reason="link_local_or_reserved")
        if addr.is_private:
            return self._result(False, host=host, scheme=scheme, reason="private_network")
        return self._result(True, host=host, scheme=scheme)

    def validate_redirects(self, urls: list[str]) -> dict[str, Any]:
        limit = 3
        if len(urls) > limit:
            return {"allowed": False, "reason": "too_many_redirects", "limit": limit}
        for url in urls:
            result = self.validate(url)
            if not result["allowed"]:
                return result
        return {"allowed": True, "redirects": len(urls), "limit": limit}


__all__ = ["UrlGuard"]
