from __future__ import annotations

import ipaddress
import socket
from typing import Any, Callable
from urllib.parse import urlsplit


class UrlGuard:
    def __init__(
        self,
        settings: Any | None = None,
        *,
        resolver: Callable[..., Any] | None = None,
    ) -> None:
        self.settings = settings
        self.resolver = resolver or socket.getaddrinfo
        self.enabled = (
            bool(getattr(settings, "url_fetch_guard_enabled", True))
            if settings is not None
            else True
        )

    def _allow_localhost(self) -> bool:
        if self.settings is None:
            return True
        return bool(getattr(self.settings, "url_fetch_allow_localhost", True))

    def _allowed_hosts(self) -> set[str]:
        raw = (
            getattr(self.settings, "url_fetch_allowed_hosts", None)
            if self.settings is not None
            else None
        )
        return {
            item.strip().casefold()
            for item in str(raw or "").split(",")
            if item.strip()
        }

    @staticmethod
    def _result(
        allowed: bool,
        *,
        host: str | None = None,
        scheme: str | None = None,
        reason: str | None = None,
        guard_enabled: bool = True,
        resolved_ips: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "allowed": allowed,
            "guard_enabled": guard_enabled,
            "host": host,
            "scheme": scheme,
            "reason": reason,
            "protocol_whitelist": ["http", "https"],
            "redirect_limit": 3,
            "resolved_ips": list(resolved_ips or []),
        }

    @staticmethod
    def _check_address(raw: str, *, allow_localhost: bool) -> str | None:
        try:
            addr = ipaddress.ip_address(str(raw).split("%", 1)[0])
        except ValueError:
            return "invalid_ip_address"
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_loopback:
            return None if allow_localhost else "loopback_not_whitelisted"
        if (
            not addr.is_global
            or addr.is_private
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            if addr.is_link_local or addr.is_reserved or addr.is_unspecified:
                return "link_local_or_reserved"
            return "private_network"
        return None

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
        if host == "localhost" or host.endswith(".localhost"):
            if self._allow_localhost():
                return self._result(True, host=host, scheme=scheme)
            return self._result(False, host=host, scheme=scheme, reason="loopback_not_whitelisted")
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            reason = self._check_address(host, allow_localhost=self._allow_localhost())
            if reason:
                return self._result(False, host=host, scheme=scheme, reason=reason)
            return self._result(
                True,
                host=host,
                scheme=scheme,
                resolved_ips=[str(literal)],
            )
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            return self._result(False, host=host, scheme=scheme, reason="invalid_port")
        try:
            infos = self.resolver(host, port, type=socket.SOCK_STREAM)
        except (OSError, ValueError):
            return self._result(False, host=host, scheme=scheme, reason="dns_resolution_failed")
        resolved: list[str] = []
        for info in infos or []:
            sockaddr = info[4] if len(info) > 4 else ()
            if not sockaddr:
                continue
            ip_text = str(sockaddr[0])
            if ip_text not in resolved:
                resolved.append(ip_text)
        if not resolved:
            return self._result(False, host=host, scheme=scheme, reason="dns_resolution_failed")
        for address in resolved:
            # A public hostname resolving to loopback/private space is a rebinding attempt.
            reason = self._check_address(address, allow_localhost=False)
            if reason:
                return self._result(
                    False,
                    host=host,
                    scheme=scheme,
                    reason=f"resolved_{reason}",
                    resolved_ips=resolved,
                )
        return self._result(True, host=host, scheme=scheme, resolved_ips=resolved)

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
