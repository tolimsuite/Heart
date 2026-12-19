"""V4-1 sliding-window/token-bucket rate limiter with Redis fallback."""

from __future__ import annotations

import math
import threading
import time
from typing import Any


class RateLimiter:
    def __init__(
        self,
        settings: Any,
        *,
        redis_client: Any | None = None,
        clock: Any | None = None,
    ) -> None:
        self.settings = settings
        self.rpm = max(1, int(getattr(settings, "rate_limit_rpm", 600) or 600))
        self.window_seconds = 60
        self.redis_client = redis_client
        self.clock = clock or time.time
        self.backend = "memory"
        self.degraded = False
        self.degradation_reason: str | None = None
        self._memory: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        if self.redis_client is None and getattr(settings, "redis_url", None):
            try:
                import redis  # lazy optional dependency

                self.redis_client = redis.from_url(
                    str(settings.redis_url), decode_responses=True
                )
                self.backend = "redis"
            except Exception as exc:
                self.degraded = True
                self.degradation_reason = (
                    f"redis_unavailable:{type(exc).__name__}"
                )
                self.redis_client = None
        elif self.redis_client is not None:
            self.backend = "redis"

    def _redis_check(self, key: str) -> tuple[bool, int]:
        bucket = int(self.clock() // self.window_seconds)
        redis_key = f"memory_gateway:rate_limit:{key}:{bucket}"
        count = int(self.redis_client.incr(redis_key))
        if count == 1:
            try:
                self.redis_client.expire(redis_key, self.window_seconds + 1)
            except Exception:
                pass
        if count > self.rpm:
            ttl = self.redis_client.ttl(redis_key)
            try:
                ttl_value = int(ttl)
            except (TypeError, ValueError):
                ttl_value = self.window_seconds
            return False, max(1, ttl_value if ttl_value > 0 else self.window_seconds)
        return True, 0

    def _memory_check(self, key: str) -> tuple[bool, int]:
        now = self.clock()
        cutoff = now - self.window_seconds
        with self._lock:
            events = [
                item for item in self._memory.get(key, []) if item > cutoff
            ]
            if len(events) >= self.rpm:
                self._memory[key] = events
                oldest = min(events) if events else now
                retry = max(1, int(math.ceil(self.window_seconds - (now - oldest))))
                return False, retry
            events.append(now)
            self._memory[key] = events
        return True, 0

    def check(self, key: str) -> dict[str, Any]:
        if self.redis_client is not None:
            try:
                allowed, retry_after = self._redis_check(key)
                return {
                    "allowed": allowed,
                    "retry_after": retry_after,
                    "limit": self.rpm,
                    "remaining": max(
                        0,
                        self.rpm
                        - int(
                            self.redis_client.get(
                                f"memory_gateway:rate_limit:{key}:{int(self.clock() // self.window_seconds)}"
                            )
                            or 0
                        ),
                    ),
                    "backend": "redis",
                    "degraded": self.degraded,
                }
            except Exception as exc:
                self.degraded = True
                self.degradation_reason = f"redis_runtime_fallback:{type(exc).__name__}"
                self.redis_client = None
                self.backend = "memory"
        allowed, retry_after = self._memory_check(key)
        with self._lock:
            remaining = max(0, self.rpm - len(self._memory.get(key, [])))
        return {
            "allowed": allowed,
            "retry_after": retry_after,
            "limit": self.rpm,
            "remaining": remaining,
            "backend": "memory",
            "degraded": self.degraded,
        }

    def reset(self) -> None:
        with self._lock:
            self._memory.clear()


__all__ = ["RateLimiter"]
