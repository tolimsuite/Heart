from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import httpx

from app.domain.errors import GatewayError
from app.core.observability.tracing import outgoing_trace_headers
from app.domain.models.model_registry import ModelEntry, ModelRegistry, UpstreamEndpointConfig


_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
_INTERNAL_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "authorization",
        "x-api-key",
        "x-tenant-id",
        "x-user-id",
        "x-project-id",
        "x-canvas-id",
        "x-role",
        "x-scopes",
    }
)
_RESPONSE_SKIP = _HOP_BY_HOP | {"content-length"}
_QUERY_SKIP = frozenset({"tenant_id", "user_id"})


@dataclass
class UpstreamResponse:
    status_code: int
    headers: dict[str, str]
    body: AsyncIterator[bytes]
    close: Callable[[], Awaitable[None]]


class UpstreamRelay:
    """Relays already-built provider HTTP requests using a route_key's upstream config."""

    def __init__(self, registry: ModelRegistry, *, credential_resolver: Any = None) -> None:
        self.registry = registry
        self._credential_resolver = credential_resolver

    def resolve(self, route_key: str) -> ModelEntry:
        entries = self.registry.by_route_key(route_key)
        if not entries:
            raise GatewayError(
                "route_key not found",
                code="route_key_not_found",
                status_code=404,
                details={"route_key": route_key},
            )
        active = [
            entry
            for entry in entries
            if str(entry.status).strip().casefold() == "active"
            and entry.upstream is not None
        ]
        if not active:
            raise GatewayError(
                "route has no active upstream relay configuration",
                code="upstream_not_configured",
                status_code=503,
                details={"route_key": route_key},
            )
        return max(active, key=lambda entry: int(entry.priority or 0))


    def split_relay_path(self, relay_path: str) -> tuple[str, str]:
        """Split '<route_key>/<upstream_path>' using registered route keys.

        Route keys may themselves contain slashes (for example
        tencent:deepseek/deepseek-flash). The longest registered prefix is
        used, trying an exact route-key match first so root relay calls keep
        working. Unknown paths raise the same route_key_not_found error as
        resolve().
        """

        raw = unquote(str(relay_path or "")).strip("/")
        if not raw:
            raise GatewayError(
                "route_key not found",
                code="route_key_not_found",
                status_code=404,
                details={"route_key": raw},
            )
        if self.registry.by_route_key(raw):
            return raw, ""
        for index in range(len(raw) - 1, 0, -1):
            if raw[index] != "/":
                continue
            prefix = raw[:index]
            suffix = raw[index + 1 :]
            if self.registry.by_route_key(prefix):
                return prefix, suffix
        raise GatewayError(
            "route_key not found",
            code="route_key_not_found",
            status_code=404,
            details={"route_key": raw},
        )

    async def forward(
        self,
        *,
        route_key: str,
        method: str,
        upstream_path: str,
        query_string: str,
        headers: Mapping[str, str],
        body: bytes,
    ) -> UpstreamResponse:
        entry = self.resolve(route_key)
        upstream = entry.upstream
        assert upstream is not None
        api_key = self._api_key(upstream)
        base_url = self._base_url(upstream)
        url = self._build_url(base_url, upstream, upstream_path, query_string, api_key)
        outgoing_headers = self._build_headers(upstream, headers, api_key)
        timeout = httpx.Timeout(
            upstream.timeout_seconds,
            connect=min(10.0, float(upstream.timeout_seconds)),
        )
        client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        try:
            request = client.build_request(
                method=method.upper(),
                url=url,
                headers=outgoing_headers,
                content=body if method.upper() not in {"GET", "HEAD"} else None,
            )
            response = await client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            await client.aclose()
            raise GatewayError(
                "upstream request timed out",
                code="upstream_timeout",
                status_code=504,
                details={"route_key": route_key},
            ) from exc
        except httpx.HTTPError as exc:
            await client.aclose()
            raise GatewayError(
                "upstream request failed",
                code="upstream_unavailable",
                status_code=502,
                details={"route_key": route_key},
            ) from exc
        except Exception:
            await client.aclose()
            raise
        response_headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in _RESPONSE_SKIP
        }

        async def close_all() -> None:
            await response.aclose()
            await client.aclose()

        async def response_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw():
                    if chunk:
                        yield chunk
            finally:
                await close_all()

        return UpstreamResponse(
            status_code=response.status_code,
            headers=response_headers,
            body=response_body(),
            close=close_all,
        )

    def _api_key(self, upstream: UpstreamEndpointConfig) -> str | None:
        env_name = str(upstream.api_key_env or "").strip()
        if not env_name:
            return None
        value = None
        if self._credential_resolver is not None:
            try:
                value = self._credential_resolver(env_name)
            except Exception:
                value = None
        elif os.getenv(env_name):
            value = os.getenv(env_name)
        if not value:
            raise GatewayError(
                "upstream credentials are not configured",
                code="upstream_credentials_missing",
                status_code=503,
                details={"api_key_env": env_name},
            )
        return str(value)

    @staticmethod
    def _build_url(
        base_url: str,
        upstream: UpstreamEndpointConfig,
        upstream_path: str,
        query_string: str,
        api_key: str | None,
    ) -> str:
        parsed = urlsplit(base_url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise GatewayError(
                "upstream base_url is invalid",
                code="upstream_config_invalid",
                status_code=503,
            ) from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port is not None and not (1 <= port <= 65535)
        ):
            raise GatewayError(
                "upstream base_url is invalid",
                code="upstream_config_invalid",
                status_code=503,
            )
        base = base_url.rstrip("/")
        suffix = (upstream_path or "").lstrip("/")
        url = f"{base}/{suffix}" if suffix else base
        pairs = [
            (key, value)
            for key, value in parse_qsl(query_string, keep_blank_values=True)
            if key not in _QUERY_SKIP
        ]
        if api_key is not None and upstream.auth_query_param:
            pairs.append((upstream.auth_query_param, api_key))
        if pairs:
            url = f"{url}?{urlencode(pairs)}"
        return url

    @staticmethod
    def _base_url(upstream: UpstreamEndpointConfig) -> str:
        if upstream.base_url:
            return upstream.base_url
        env_name = str(upstream.base_url_env or "").strip()
        value = os.getenv(env_name) if env_name else None
        if not value or not value.strip():
            raise GatewayError(
                "upstream base_url is not configured",
                code="upstream_base_url_missing",
                status_code=503,
                details={"base_url_env": env_name},
            )
        return value.strip().rstrip("/")

    @staticmethod
    def _build_headers(
        upstream: UpstreamEndpointConfig,
        incoming: Mapping[str, str],
        api_key: str | None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {}
        for key, value in incoming.items():
            lower = str(key).strip().casefold()
            if (
                lower in _HOP_BY_HOP
                or lower in _INTERNAL_HEADERS
                or lower.startswith("x-heart-")
            ):
                continue
            headers[str(key)] = str(value)
        header_name = str(upstream.auth_header or "").strip()
        if api_key is not None and header_name:
            headers[header_name] = f"{upstream.auth_prefix or ''}{api_key}"
        for key, value in (upstream.extra_headers or {}).items():
            headers[str(key)] = str(value)
        for key in list(headers):
            if str(key).casefold() in {"traceparent", "tracestate"}:
                headers.pop(key, None)
        headers.update(outgoing_trace_headers())
        return headers


__all__ = ["UpstreamRelay", "UpstreamResponse"]
