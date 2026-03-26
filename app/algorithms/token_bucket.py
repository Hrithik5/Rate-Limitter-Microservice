"""
Token Bucket Rate Limiting Algorithm.

HOW IT WORKS:
    Imagine a bucket that holds tokens:
    
    ┌─────────────┐
    │  ● ● ● ● ●  │  ← bucket has 5 tokens (capacity = 5)
    │  ● ● ● ● ●  │
    └─────────────┘
    
    - Each request CONSUMES one token from the bucket
    - Tokens are REFILLED at a fixed rate (e.g., 10 tokens/second)
    - If the bucket is EMPTY → request is rejected (429)
    - The bucket has a MAX CAPACITY — tokens don't accumulate infinitely

    Example with capacity=10, refill_rate=2/sec:
        t=0.0s: bucket=10 (full)
        t=0.5s: 6 requests → bucket=4, 6 allowed
        t=1.0s: refill adds 1 token (0.5s × 2/s) → bucket=5
        t=1.0s: 5 requests → bucket=0, all allowed
        t=1.0s: 1 request → bucket=0, REJECTED (429)
        t=5.0s: refill adds 10 tokens → bucket=10 (capped at capacity)

WHY USE IT?
    ✅ Allows controlled bursts (up to bucket capacity)
    ✅ Smooth, predictable behavior
    ✅ Industry standard (used by AWS, Google Cloud, Stripe)
    ✅ Flexible: tune capacity and refill rate independently
    
    ❌ Slightly more complex than Fixed/Sliding Window
    ❌ Requires atomic operations (Lua script in Redis) to prevent race conditions

WHY A LUA SCRIPT?
    The token bucket needs to:
    1. Read the current token count and last refill timestamp
    2. Calculate how many tokens to add based on elapsed time
    3. Deduct one token if available
    4. Write the new state back
    
    Without Lua, steps 1-4 are NOT atomic — another request could read stale
    data between steps. Redis Lua scripts run atomically (Redis is single-threaded),
    guaranteeing correctness even under extreme concurrency.
"""

import redis.asyncio as redis
from redis.exceptions import ResponseError

from app.algorithms.base import RateLimiterAlgorithm, RateLimitResult


# Lua script for atomic token bucket operations
# This runs entirely inside Redis — no network round-trips between steps
TOKEN_BUCKET_SCRIPT = """
-- KEYS[1] = bucket key (e.g., "rl:token:192.168.1.1")
-- ARGV[1] = bucket capacity (max tokens)
-- ARGV[2] = refill rate (tokens per second)
-- ARGV[3] = current timestamp (seconds, float as string)
-- ARGV[4] = TTL for the key (seconds)

local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])

-- Get current state (or nil if first request)
local bucket = redis.call('HMGET', key, 'tokens', 'last_refill')
local tokens = tonumber(bucket[1])
local last_refill = tonumber(bucket[2])

-- Initialize bucket if it doesn't exist (first request ever)
if tokens == nil then
    tokens = capacity
    last_refill = now
end

-- Calculate tokens to add since last refill
-- elapsed × refill_rate = new tokens to add
local elapsed = math.max(0, now - last_refill)
local new_tokens = elapsed * refill_rate

-- Add new tokens but cap at capacity (bucket can't overflow)
tokens = math.min(capacity, tokens + new_tokens)

-- Try to consume one token
local allowed = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
end

-- Save state back to Redis
redis.call('HSET', key, 'tokens', tostring(tokens), 'last_refill', tostring(now))
-- Set expiry so abandoned buckets are garbage-collected
redis.call('EXPIRE', key, ttl)

-- Return: [allowed (0/1), remaining tokens, seconds until next token]
local next_token_seconds = 0
if tokens < 1 then
    next_token_seconds = (1 - tokens) / refill_rate
end

return {allowed, math.floor(tokens), tostring(next_token_seconds)}
"""


class TokenBucketLimiter(RateLimiterAlgorithm):
    """
    Token Bucket rate limiter using Redis Lua scripting for atomicity.
    
    Maps the standard (limit, window) parameters to bucket parameters:
    - capacity = limit (max burst size)
    - refill_rate = limit / window_seconds (sustainable request rate)
    
    This mapping ensures that over any window_seconds period, at most
    `limit` requests are served — matching the behavior of other algorithms.
    """

    def __init__(self, redis_client: redis.Redis) -> None:
        super().__init__(redis_client)
        self._script = self.redis.register_script(TOKEN_BUCKET_SCRIPT)

    async def is_allowed(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """
        Attempt to consume one token from the bucket.

        PARAMETER MAPPING:
        We receive (limit=100, window=60s) and convert to token bucket params:
          - capacity = 100 tokens (allows burst up to 100)
          - refill_rate = 100/60 ≈ 1.667 tokens/second
          - This means sustained rate = 100 requests per 60s (same as other algos)
          - But short bursts up to 100 are allowed (token bucket advantage)

        ATOMICITY:
        The entire check-and-deduct happens inside a Redis Lua script.
        Redis executes Lua scripts atomically (single-threaded event loop),
        so no race conditions are possible.
        """
        import time

        bucket_key = f"{key}:bucket"
        capacity = limit
        refill_rate = limit / window_seconds
        now = time.time()
        # TTL = 2× window — bucket expires if client goes silent
        ttl = window_seconds * 2

        try:
            result = await self._script(
                keys=[bucket_key],
                args=[capacity, refill_rate, now, ttl],
            )
        except ResponseError as e:
            # Fallback for some versions of fakeredis that don't support async evalsha
            if "unknown command 'evalsha'" in str(e).lower():
                result = await self.redis.eval(
                    TOKEN_BUCKET_SCRIPT,
                    1,  # one key
                    bucket_key,
                    capacity, refill_rate, now, ttl,
                )
            else:
                raise

        allowed = bool(result[0])
        remaining = int(result[1])
        # Lua returns next_token_seconds as a string (floats in Lua → Redis)
        next_token_secs = float(result[2]) if result[2] else 0.0

        # reset_after: time until the bucket would be full again
        tokens_needed = capacity - remaining
        reset_after = tokens_needed / refill_rate if refill_rate > 0 else 0.0

        return RateLimitResult(
            allowed=allowed,
            limit=limit,
            remaining=remaining,
            reset_after=reset_after if allowed else next_token_secs,
            current=limit - remaining,
        )

    async def reset(self, key: str) -> None:
        """Delete the token bucket, effectively resetting it to full capacity on next request."""
        bucket_key = f"{key}:bucket"
        await self.redis.delete(bucket_key)
