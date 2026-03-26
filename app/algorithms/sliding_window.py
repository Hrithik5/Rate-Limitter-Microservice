"""
Sliding Window Counter Rate Limiting Algorithm.

HOW IT WORKS:
    Solves the "burst at boundary" problem of Fixed Window by blending
    the counts of the PREVIOUS window and the CURRENT window.

    Imagine two adjacent windows:
    
        Previous Window       Current Window
    |──────────────────|────────•─────────|
    0:00            1:00    1:25       2:00
                                ^
                            Now (25s into current window)

    Weight formula:
        effective_count = (prev_count × overlap_ratio) + current_count
    
    Where overlap_ratio = 1 - (elapsed_in_current / window_size)
    
    Example:
        - Window = 60s, limit = 100
        - Previous window had 80 requests
        - Current window (25s in) has 30 requests
        - overlap_ratio = 1 - (25/60) = 0.583
        - effective_count = (80 × 0.583) + 30 = 46.67 + 30 = 76.67
        → Still under 100 → allowed

WHY USE IT?
    ✅ Best balance of accuracy and performance
    ✅ Low memory (only 2 keys per client at any time)
    ✅ No boundary burst problem
    ✅ Uses simple Redis operations (GET/INCR/EXPIRE)
    
    ❌ Slightly approximate (not exact sliding window)
       But the approximation error is < 0.003% in practice (Cloudflare research)

REDIS OPERATIONS:
    Pipeline with 4 ops in a single round-trip:
    1. GET previous window count
    2. INCR current window count
    3. EXPIRE previous window key (cleanup)
    4. EXPIRE current window key (cleanup)
"""

import time

import redis.asyncio as redis

from app.algorithms.base import RateLimiterAlgorithm, RateLimitResult


class SlidingWindowLimiter(RateLimiterAlgorithm):
    """
    Sliding Window Counter rate limiter.
    
    Uses a weighted average of the current and previous fixed windows
    to approximate a true sliding window. This is the algorithm used
    by Cloudflare, Stripe, and most production rate limiters.
    """

    def __init__(self, redis_client: redis.Redis) -> None:
        super().__init__(redis_client)

    def _get_window_keys(
        self, key: str, window_seconds: int
    ) -> tuple[str, str, float, float]:
        """
        Compute Redis keys for the current and previous windows.

        Returns:
            (prev_key, curr_key, elapsed_in_current, reset_after)
            
            - prev_key: Redis key for the previous window's counter
            - curr_key: Redis key for the current window's counter
            - elapsed_in_current: how far we are into the current window (seconds)
            - reset_after: seconds until the current window ends
        """
        now = time.time()
        current_window = int(now // window_seconds) * window_seconds
        previous_window = current_window - window_seconds

        prev_key = f"{key}:{previous_window}"
        curr_key = f"{key}:{current_window}"

        elapsed_in_current = now - current_window
        reset_after = float(window_seconds) - elapsed_in_current

        return prev_key, curr_key, elapsed_in_current, reset_after

    async def is_allowed(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """
        Check rate limit using weighted sliding window.

        FLOW:
        1. Compute keys for previous and current windows
        2. In a single pipeline:
           a. GET previous window count
           b. INCR current window count (always increment first, check after)
           c. Set EXPIRE on both keys for automatic cleanup
        3. Calculate weighted count:
           effective = prev_count × (1 - elapsed/window) + curr_count
        4. If effective > limit → reject

        WHY increment BEFORE checking?
        - We need to count THIS request too
        - If we checked first and then incremented, two concurrent requests
          could both see count=99 (under limit=100) and both pass, reaching 101
        - Increment-first is pessimistic but correct under concurrency
        """
        prev_key, curr_key, elapsed, reset_after = self._get_window_keys(
            key, window_seconds
        )

        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.get(prev_key)
            pipe.incr(curr_key)
            # Set TTL = 2 * window so the "previous" window key survives
            # long enough to be used in the next window's calculation
            pipe.expire(curr_key, window_seconds * 2, nx=True)
            pipe.expire(prev_key, window_seconds * 2, nx=True)
            results = await pipe.execute()

        # Parse results
        prev_count = int(results[0]) if results[0] else 0
        curr_count = int(results[1])  # INCR returns the new count

        # Calculate the overlap ratio:
        # How much of the previous window still "counts" in our sliding view
        overlap_ratio = max(0.0, 1.0 - (elapsed / window_seconds))

        # Weighted effective count
        effective_count = (prev_count * overlap_ratio) + curr_count

        allowed = effective_count <= limit
        remaining = max(0, int(limit - effective_count))

        return RateLimitResult(
            allowed=allowed,
            limit=limit,
            remaining=remaining,
            reset_after=reset_after,
            current=int(effective_count),
        )

    async def reset(self, key: str) -> None:
        """Reset by deleting both current and previous window keys."""
        async for match_key in self.redis.scan_iter(match=f"{key}:*"):
            await self.redis.delete(match_key)
