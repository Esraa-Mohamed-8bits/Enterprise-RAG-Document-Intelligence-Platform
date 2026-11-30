"""Fixed-window rate limiting.

A fixed window can admit up to 2x the limit across a window boundary; that is an
accepted trade-off for an O(1), single-round-trip Redis implementation. The
limiter fails open (and logs) if Redis is unavailable: losing rate limiting
briefly is preferable to taking the whole API down with the cache.
"""

from __future__ import annotations

import hashlib
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis

from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_after_s: int


class RateLimiter(Protocol):
    async def hit(
        self, bucket: str, identity: str, limit: int, window_s: int
    ) -> RateLimitResult: ...


def _window(window_s: int, now: float) -> tuple[int, int]:
    start = int(now // window_s) * window_s
    return start, max(1, math.ceil(start + window_s - now))


def _key(bucket: str, identity: str, window_start: int) -> str:
    # Identities may be emails or IPs: hash them so raw values never sit in Redis keys.
    digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
    return f"rl:{bucket}:{digest}:{window_start}"


class RedisRateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, bucket: str, identity: str, limit: int, window_s: int) -> RateLimitResult:
        start, reset = _window(window_s, time.time())
        key = _key(bucket, identity, start)
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(key)
                pipe.expire(key, window_s + 1)
                count, _ = await pipe.execute()
        except Exception as exc:  # fail open, see module docstring
            logger.warning("rate_limiter_unavailable", error=type(exc).__name__)
            return RateLimitResult(True, limit, limit, reset)
        return RateLimitResult(int(count) <= limit, limit, max(0, limit - int(count)), reset)


class InMemoryRateLimiter:
    """Single-process limiter for tests and local development.

    ``clock`` is injectable so tests are not sensitive to window boundaries.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._counts: dict[str, int] = {}
        self._clock = clock

    async def hit(self, bucket: str, identity: str, limit: int, window_s: int) -> RateLimitResult:
        start, reset = _window(window_s, self._clock())
        key = _key(bucket, identity, start)
        self._counts[key] = self._counts.get(key, 0) + 1
        count = self._counts[key]
        return RateLimitResult(count <= limit, limit, max(0, limit - count), reset)
