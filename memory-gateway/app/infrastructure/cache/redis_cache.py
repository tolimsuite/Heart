from __future__ import annotations

import json
import threading
import time
from collections import defaultdict, deque
from typing import Any, Callable, Protocol

from app.config.settings import Settings
from app.infrastructure.status import DegradationTracker, safe_reason


class CacheUnavailable(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CacheBackend(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(
        self, key: str, value: str, ttl_seconds: int | None = None
    ) -> None: ...

    def delete(self, key: str) -> None: ...

    def exists(self, key: str) -> bool: ...

    def get_json(self, key: str) -> Any | None: ...

    def set_json(
        self, key: str, value: Any, ttl_seconds: int | None = None
    ) -> None: ...

    def incr(
        self, key: str, amount: int = 1, ttl_seconds: int | None = None
    ) -> int: ...

    def enqueue(self, queue_name: str, payload: str) -> int: ...

    def dequeue(
        self, queue_name: str, timeout_seconds: int = 0
    ) -> str | None: ...


class InMemoryCache:
    """Thread-safe local fallback with TTL and lightweight queue helpers."""

    def __init__(
        self,
        *,
        degraded: bool = False,
        degradation_reason: str | None = None,
    ) -> None:
        self._values: dict[str, tuple[str, float | None]] = {}
        self._counters: dict[str, int] = {}
        self._queues: dict[str, deque[str]] = defaultdict(deque)
        self._lock = threading.RLock()
        self.degraded = degraded
        self.degradation_reason = degradation_reason

    @staticmethod
    def _expired(expires_at: float | None) -> bool:
        return expires_at is not None and expires_at <= time.monotonic()

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._values.get(key)
            if item is None:
                return None
            value, expires_at = item
            if self._expired(expires_at):
                self._values.pop(key, None)
                return None
            return value

    def set(
        self, key: str, value: str, ttl_seconds: int | None = None
    ) -> None:
        expires_at = (
            time.monotonic() + max(1, int(ttl_seconds))
            if ttl_seconds is not None
            else None
        )
        with self._lock:
            self._values[key] = (str(value), expires_at)

    def delete(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)
            self._counters.pop(key, None)

    def exists(self, key: str) -> bool:
        return self.get(key) is not None

    def get_json(self, key: str) -> Any | None:
        value = self.get(key)
        if value is None:
            return None
        try:
            return json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def set_json(
        self, key: str, value: Any, ttl_seconds: int | None = None
    ) -> None:
        self.set(
            key,
            json.dumps(value, ensure_ascii=False, default=str),
            ttl_seconds,
        )

    def incr(
        self, key: str, amount: int = 1, ttl_seconds: int | None = None
    ) -> int:
        with self._lock:
            existing = self._values.get(key)
            expires_at = (
                existing[1]
                if existing is not None and not self._expired(existing[1])
                else (
                    time.monotonic() + max(1, int(ttl_seconds))
                    if ttl_seconds is not None
                    else None
                )
            )
            current = self._counters.get(key, 0) + int(amount)
            self._counters[key] = current
            self._values[key] = (str(current), expires_at)
            return current

    def enqueue(self, queue_name: str, payload: str) -> int:
        with self._lock:
            self._queues[queue_name].append(str(payload))
            return len(self._queues[queue_name])

    def dequeue(
        self, queue_name: str, timeout_seconds: int = 0
    ) -> str | None:
        deadline = time.monotonic() + max(0, int(timeout_seconds))
        while True:
            with self._lock:
                queue = self._queues.get(queue_name)
                if queue:
                    return queue.popleft()
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)

    def healthcheck(self) -> dict[str, Any]:
        return {"backend": "memory", "status": "healthy"}


class RedisCache:
    """Minimal Redis adapter with lazy import and no mandatory connection."""

    def __init__(
        self,
        url: str,
        *,
        client: Any | None = None,
        timeout_ms: int = 1_000,
        prefix: str = "memory-gateway:",
    ) -> None:
        if not url:
            raise CacheUnavailable("missing_config:REDIS_URL")
        self.url = url
        self.timeout_ms = max(100, int(timeout_ms or 1_000))
        self.prefix = prefix
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            import redis
        except ImportError as exc:  # pragma: no cover - optional install
            raise CacheUnavailable("missing_dependency:redis") from exc
        self._client = redis.Redis.from_url(
            self.url,
            decode_responses=True,
            socket_connect_timeout=self.timeout_ms / 1000.0,
            socket_timeout=self.timeout_ms / 1000.0,
        )
        return self._client

    def _key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def ping(self) -> bool:
        return bool(self._get_client().ping())

    def get(self, key: str) -> str | None:
        value = self._get_client().get(self._key(key))
        return None if value is None else str(value)

    def set(
        self, key: str, value: str, ttl_seconds: int | None = None
    ) -> None:
        if ttl_seconds is None:
            self._get_client().set(self._key(key), str(value))
        else:
            self._get_client().setex(
                self._key(key), max(1, int(ttl_seconds)), str(value)
            )

    def delete(self, key: str) -> None:
        self._get_client().delete(self._key(key))

    def exists(self, key: str) -> bool:
        return bool(self._get_client().exists(self._key(key)))

    def get_json(self, key: str) -> Any | None:
        value = self.get(key)
        if value is None:
            return None
        try:
            return json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def set_json(
        self, key: str, value: Any, ttl_seconds: int | None = None
    ) -> None:
        self.set(
            key,
            json.dumps(value, ensure_ascii=False, default=str),
            ttl_seconds,
        )

    def incr(
        self, key: str, amount: int = 1, ttl_seconds: int | None = None
    ) -> int:
        value = int(self._get_client().incrby(self._key(key), int(amount)))
        if ttl_seconds is not None and value == int(amount):
            self._get_client().expire(self._key(key), max(1, int(ttl_seconds)))
        return value

    def enqueue(self, queue_name: str, payload: str) -> int:
        return int(self._get_client().lpush(self._key(queue_name), str(payload)))

    def dequeue(
        self, queue_name: str, timeout_seconds: int = 0
    ) -> str | None:
        if timeout_seconds > 0:
            item = self._get_client().blpop(
                [self._key(queue_name)], timeout=max(1, int(timeout_seconds))
            )
            if not item:
                return None
            value = item[1] if isinstance(item, (list, tuple)) else item
            return str(value)
        value = self._get_client().rpop(self._key(queue_name))
        return None if value is None else str(value)

    def healthcheck(self) -> dict[str, Any]:
        started = time.perf_counter()
        self.ping()
        return {
            "backend": "redis",
            "status": "healthy",
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }


class FallbackCache:
    def __init__(
        self,
        primary: CacheBackend,
        fallback: CacheBackend,
        *,
        on_degrade: Callable[[str], None] | None = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.on_degrade = on_degrade
        self._degraded = False
        self._reason: str | None = None

    @property
    def degraded(self) -> bool:
        return self._degraded

    @property
    def degradation_reason(self) -> str | None:
        return self._reason

    def _mark_degraded(self, exc: BaseException) -> None:
        self._degraded = True
        self._reason = safe_reason(exc, "cache_unavailable")
        if self.on_degrade is not None:
            try:
                self.on_degrade(self._reason)
            except Exception:
                pass

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        try:
            return getattr(self.primary, method)(*args, **kwargs)
        except Exception as exc:
            self._mark_degraded(exc)
            return getattr(self.fallback, method)(*args, **kwargs)

    def get(self, key: str) -> str | None:
        return self._call("get", key)

    def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        self._call("set", key, value, ttl_seconds)

    def delete(self, key: str) -> None:
        self._call("delete", key)

    def exists(self, key: str) -> bool:
        return bool(self._call("exists", key))

    def get_json(self, key: str) -> Any | None:
        return self._call("get_json", key)

    def set_json(
        self, key: str, value: Any, ttl_seconds: int | None = None
    ) -> None:
        self._call("set_json", key, value, ttl_seconds)

    def incr(
        self, key: str, amount: int = 1, ttl_seconds: int | None = None
    ) -> int:
        return int(self._call("incr", key, amount, ttl_seconds))

    def enqueue(self, queue_name: str, payload: str) -> int:
        return int(self._call("enqueue", queue_name, payload))

    def dequeue(
        self, queue_name: str, timeout_seconds: int = 0
    ) -> str | None:
        return self._call("dequeue", queue_name, timeout_seconds)


def build_cache(
    settings: Settings,
    *,
    tracker: DegradationTracker | None = None,
    client: Any | None = None,
) -> CacheBackend:
    if not settings.redis_url:
        if tracker is not None:
            tracker.register("cache", requested="memory", effective="memory")
        return InMemoryCache()
    try:
        redis_cache = RedisCache(
            settings.redis_url,
            client=client,
            timeout_ms=settings.redis_connect_timeout_ms,
        )
        if client is None:
            redis_cache.ping()
    except Exception as exc:
        reason = safe_reason(exc, "redis_unavailable")
        if tracker is not None:
            tracker.register(
                "cache",
                requested="redis",
                effective="memory",
                degraded=True,
                reason=reason,
            )
        return InMemoryCache(degraded=True, degradation_reason=reason)
    if tracker is not None:
        tracker.register("cache", requested="redis", effective="redis")
    return FallbackCache(
        redis_cache,
        InMemoryCache(),
        on_degrade=(
            tracker.callback("cache", effective="memory") if tracker else None
        ),
    )


__all__ = [
    "CacheBackend",
    "CacheUnavailable",
    "FallbackCache",
    "InMemoryCache",
    "RedisCache",
    "build_cache",
]
