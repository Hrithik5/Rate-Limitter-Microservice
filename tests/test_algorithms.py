"""
Unit tests for rate limiting algorithms.

TESTING STRATEGY:
    Each algorithm is tested in isolation against fakeredis.
    We test:
    1. Requests within the limit → should be allowed
    2. Requests exceeding the limit → should be rejected
    3. The result metadata (remaining, limit, reset_after) is correct
    4. Counter reset works
    5. Independent keys don't interfere with each other
"""

import pytest
import fakeredis.aioredis

from app.algorithms.fixed_window import FixedWindowLimiter
from app.algorithms.sliding_window import SlidingWindowLimiter
from app.algorithms.token_bucket import TokenBucketLimiter


@pytest.fixture
async def redis_client():
    """Fresh fakeredis for each test."""
    server = fakeredis.FakeServer()
    client = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    yield client
    await client.aclose()


# ── Fixed Window Tests ────────────────────────────────────


class TestFixedWindow:
    """Tests for the Fixed Window rate limiter."""

    @pytest.fixture
    def limiter(self, redis_client):
        return FixedWindowLimiter(redis_client)

    async def test_allows_requests_within_limit(self, limiter):
        """Requests under the limit should all be allowed."""
        for i in range(5):
            result = await limiter.is_allowed("test:client1", limit=5, window_seconds=60)
            if i < 5:
                assert result.allowed, f"Request {i+1} should be allowed"

    async def test_rejects_requests_over_limit(self, limiter):
        """The (limit+1)th request should be rejected."""
        limit = 3
        for i in range(limit):
            result = await limiter.is_allowed("test:client2", limit=limit, window_seconds=60)
            assert result.allowed, f"Request {i+1} should be allowed"

        # This request should be denied
        result = await limiter.is_allowed("test:client2", limit=limit, window_seconds=60)
        assert not result.allowed, "Request over limit should be rejected"

    async def test_remaining_decreases(self, limiter):
        """Remaining count should decrease with each request."""
        limit = 5
        for i in range(limit):
            result = await limiter.is_allowed("test:client3", limit=limit, window_seconds=60)
            assert result.remaining == limit - (i + 1)

    async def test_independent_keys(self, limiter):
        """Different clients should have independent counters."""
        limit = 2

        # Exhaust client A's limit
        for _ in range(limit):
            await limiter.is_allowed("test:clientA", limit=limit, window_seconds=60)
        result_a = await limiter.is_allowed("test:clientA", limit=limit, window_seconds=60)
        assert not result_a.allowed

        # Client B should still be allowed
        result_b = await limiter.is_allowed("test:clientB", limit=limit, window_seconds=60)
        assert result_b.allowed

    async def test_result_metadata(self, limiter):
        """Result should contain correct metadata."""
        result = await limiter.is_allowed("test:meta", limit=10, window_seconds=60)
        assert result.limit == 10
        assert result.remaining == 9
        assert result.current == 1
        assert result.reset_after > 0

    async def test_reset(self, limiter):
        """Reset should clear the counter."""
        limit = 2
        for _ in range(limit):
            await limiter.is_allowed("test:reset", limit=limit, window_seconds=60)

        # Should be at limit
        result = await limiter.is_allowed("test:reset", limit=limit, window_seconds=60)
        assert not result.allowed

        # Reset
        await limiter.reset("test:reset")

        # Should be allowed again
        result = await limiter.is_allowed("test:reset", limit=limit, window_seconds=60)
        assert result.allowed


# ── Sliding Window Tests ──────────────────────────────────


class TestSlidingWindow:
    """Tests for the Sliding Window Counter rate limiter."""

    @pytest.fixture
    def limiter(self, redis_client):
        return SlidingWindowLimiter(redis_client)

    async def test_allows_requests_within_limit(self, limiter):
        """Requests under the limit should be allowed."""
        for i in range(5):
            result = await limiter.is_allowed("test:sw1", limit=10, window_seconds=60)
            assert result.allowed, f"Request {i+1} should be allowed"

    async def test_rejects_requests_over_limit(self, limiter):
        """Requests exceeding the limit should be rejected."""
        limit = 3
        for i in range(limit):
            result = await limiter.is_allowed("test:sw2", limit=limit, window_seconds=60)
            assert result.allowed

        result = await limiter.is_allowed("test:sw2", limit=limit, window_seconds=60)
        assert not result.allowed

    async def test_remaining_count(self, limiter):
        """Remaining should decrease correctly."""
        limit = 5
        result = await limiter.is_allowed("test:sw3", limit=limit, window_seconds=60)
        assert result.remaining == limit - 1

    async def test_independent_keys(self, limiter):
        """Different keys should be independent."""
        limit = 1
        await limiter.is_allowed("test:sw_a", limit=limit, window_seconds=60)
        result_a = await limiter.is_allowed("test:sw_a", limit=limit, window_seconds=60)
        assert not result_a.allowed

        result_b = await limiter.is_allowed("test:sw_b", limit=limit, window_seconds=60)
        assert result_b.allowed

    async def test_reset(self, limiter):
        """Reset should clear the sliding window counters."""
        limit = 1
        await limiter.is_allowed("test:sw_reset", limit=limit, window_seconds=60)
        result = await limiter.is_allowed("test:sw_reset", limit=limit, window_seconds=60)
        assert not result.allowed

        await limiter.reset("test:sw_reset")

        result = await limiter.is_allowed("test:sw_reset", limit=limit, window_seconds=60)
        assert result.allowed


# ── Token Bucket Tests ────────────────────────────────────


class TestTokenBucket:
    """Tests for the Token Bucket rate limiter."""

    @pytest.fixture
    def limiter(self, redis_client):
        return TokenBucketLimiter(redis_client)

    async def test_allows_requests_within_capacity(self, limiter):
        """Requests up to bucket capacity should be allowed."""
        for i in range(5):
            result = await limiter.is_allowed("test:tb1", limit=5, window_seconds=60)
            assert result.allowed, f"Request {i+1} should be allowed (within capacity)"

    async def test_rejects_when_bucket_empty(self, limiter):
        """Requests beyond capacity should be rejected (no time for refill)."""
        limit = 3
        for _ in range(limit):
            result = await limiter.is_allowed("test:tb2", limit=limit, window_seconds=60)
            assert result.allowed

        result = await limiter.is_allowed("test:tb2", limit=limit, window_seconds=60)
        assert not result.allowed

    async def test_remaining_decreases(self, limiter):
        """Remaining tokens should decrease with each request."""
        limit = 5
        result = await limiter.is_allowed("test:tb3", limit=limit, window_seconds=60)
        assert result.remaining == limit - 1

    async def test_independent_keys(self, limiter):
        """Different keys have independent buckets."""
        limit = 1
        await limiter.is_allowed("test:tb_a", limit=limit, window_seconds=60)
        result_a = await limiter.is_allowed("test:tb_a", limit=limit, window_seconds=60)
        assert not result_a.allowed

        result_b = await limiter.is_allowed("test:tb_b", limit=limit, window_seconds=60)
        assert result_b.allowed

    async def test_reset(self, limiter):
        """Reset should restore the bucket to full capacity."""
        limit = 1
        await limiter.is_allowed("test:tb_reset", limit=limit, window_seconds=60)
        result = await limiter.is_allowed("test:tb_reset", limit=limit, window_seconds=60)
        assert not result.allowed

        await limiter.reset("test:tb_reset")

        result = await limiter.is_allowed("test:tb_reset", limit=limit, window_seconds=60)
        assert result.allowed
