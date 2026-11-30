from __future__ import annotations

import os
import uuid

import pytest
from redis.asyncio import Redis

from app.services.rate_limit import InMemoryRateLimiter, RedisRateLimiter


async def test_in_memory_limiter() -> None:
    limiter = InMemoryRateLimiter(clock=lambda: 0.0)
    results = [await limiter.hit("b", "alice", 3, 60) for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert (await limiter.hit("b", "bob", 3, 60)).allowed  # identities are independent
    assert (await limiter.hit("other", "alice", 3, 60)).allowed  # buckets are independent


async def test_redis_limiter_fails_open_when_unavailable() -> None:
    redis = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    try:
        result = await RedisRateLimiter(redis).hit("b", "alice", 1, 60)
    finally:
        await redis.aclose()
    assert result.allowed


@pytest.mark.integration
@pytest.mark.skipif(not os.getenv("NEXA_TEST_REDIS_URL"), reason="NEXA_TEST_REDIS_URL not set")
async def test_redis_limiter() -> None:
    redis = Redis.from_url(os.environ["NEXA_TEST_REDIS_URL"])
    identity = f"user-{uuid.uuid4()}"
    try:
        limiter = RedisRateLimiter(redis)
        results = [await limiter.hit("test", identity, 2, 60) for _ in range(3)]
        assert [r.allowed for r in results] == [True, True, False]
        keys = [k async for k in redis.scan_iter("rl:test:*")]
        assert keys and all(identity.encode() not in k for k in keys)  # identity hashed in keys
        assert 0 < await redis.ttl(keys[0]) <= 61
    finally:
        async for key in redis.scan_iter("rl:test:*"):
            await redis.delete(key)
        await redis.aclose()
