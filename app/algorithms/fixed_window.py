"""
Fixed Window Rate Limiting Algorithm.

HOW IT WORKS:
    Time is divided into fixed windows (e.g., every 60 seconds):
    
        Window 1          Window 2          Window 3
    |──────────────────|──────────────────|──────────────────|
    0:00            1:00              2:00              3:00
    
    Each window has its own counter. When a request arrives:
    1. Compute the current window key (e.g., "rl:192.168.1.1:1711234560")
    2. Increment the counter atomically using Redis INCR
    3. If the counter exceeds the limit → reject (429)
    4. Set an expiry on the key so old windows are auto-cleaned

WHY USE IT?
    ✅ Simplest to implement and understand
    ✅ Very low memory usage (one key per client per window)
    ✅ Atomic operations — no race conditions
    
    ❌ "Burst at boundary" problem:
       If a client sends 100 requests at 0:59 and 100 at 1:01,
       they get 200 requests in 2 seconds (across two windows).
       The Sliding Window algorithm fixes this.

REDIS OPERATIONS:
    - INCR: atomic increment (creates key if it doesn't exist)
    - EXPIRE: sets TTL so old windows are garbage-collected
    - TTL: get remaining time to live for the window key
    - Pipeline: batches INCR + EXPIRE into one round-trip
"""

import time

import redis.asyncio as redis

from app.algorithms.base import RateLimiterAlgorithm, RateLimitResult


class FixedWindowLimiter(RateLimiterAlgorithm):
    """
    Fixed Window rate limiter using Redis INCR + EXPIRE.
    
    Each window is identified by: {key}:{window_start_timestamp}
    """

    def __init__(self, redis_client: redis.Redis) -> None:
        super().__init__(redis_client)

    def _get_window_key(self, key: str, window_seconds: int) -> tuple[str, int]:
        """
        Generate the Redis key for the current time window.

        WHY floor division?
        - floor(current_time / window_size) gives us a unique integer per window
        - Multiplying back gives the exact window start timestamp
        - All requests in the same window map to the same Redis key

        Returns:
            (redis_key, window_start_timestamp)
        """
        now = time.time()
        window_start = int(now // window_seconds) * window_seconds
        redis_key = f"{key}:{window_start}"
        return redis_key, window_start

    async def is_allowed(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """
        Check if the request is within the rate limit for the current fixed window.

        ATOMICITY:
        We use a Redis pipeline to batch INCR + EXPIRE into a single round-trip.
        INCR is already atomic, but we need EXPIRE to be set on the FIRST request
        in a new window. Using `nx=True` on EXPIRE ensures we only set TTL once.

        FLOW:
        1. Build the window key: "rl:client_ip:1711234560"
        2. INCR the count (returns new count)
        3. EXPIRE with NX (only sets TTL if not already set — first request in window)
        4. Compare count vs limit
        """
        window_key, window_start = self._get_window_key(key, window_seconds)

        # Pipeline = one network round-trip to Redis instead of three
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(window_key)
            # nx=True: only set expiry if no TTL exists (first request in this window)
            pipe.expire(window_key, window_seconds, nx=True)
            pipe.ttl(window_key)
            results = await pipe.execute()

        current_count = results[0]  # INCR result: new count after increment
        ttl = results[2]  # TTL result: seconds until this window's key expires

        # If TTL is -1 (no expiry) or -2 (key gone), default to full window
        reset_after = float(max(ttl, 0)) if ttl > 0 else float(window_seconds)

        allowed = current_count <= limit
        remaining = max(0, limit - current_count)

        return RateLimitResult(
            allowed=allowed,
            limit=limit,
            remaining=remaining,
            reset_after=reset_after,
            current=current_count,
        )

    async def reset(self, key: str) -> None:
        """
        Reset rate limit by deleting all keys matching the pattern.

        WHY SCAN instead of KEYS?
        - KEYS blocks Redis on large datasets (O(N) blocking command)
        - SCAN is cursor-based and non-blocking
        """
        async for match_key in self.redis.scan_iter(match=f"{key}:*"):
            await self.redis.delete(match_key)
