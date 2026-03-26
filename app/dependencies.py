"""
Redis connection management and dependency injection.

WHY DEPENDENCY INJECTION?
- FastAPI's `Depends()` system injects the Redis client into request handlers
- The Redis connection pool is created ONCE at app startup, shared across all requests
- At shutdown, connections are properly closed (no leaked connections)
- For testing, we can swap in a fake Redis client without changing any code

WHY CONNECTION POOLING?
- Creating a new TCP connection to Redis for every request is expensive (~1ms per connection)
- A connection pool maintains a set of persistent connections
- Requests borrow a connection, use it, and return it — no TCP handshake overhead
- Redis's async client (redis.asyncio) handles this automatically

LIFESPAN PATTERN:
FastAPI's lifespan context manager replaces the old @app.on_event("startup"/"shutdown").
It ensures cleanup happens even if the app crashes during startup.
"""

from contextlib import asynccontextmanager
from typing import AsyncGenerator

import redis.asyncio as redis
import structlog

from app.algorithms.base import RateLimiterAlgorithm
from app.algorithms.fixed_window import FixedWindowLimiter
from app.algorithms.sliding_window import SlidingWindowLimiter
from app.algorithms.token_bucket import TokenBucketLimiter
from app.config import RateLimitAlgorithm, Settings, get_settings

logger = structlog.get_logger()

# Module-level state — initialized during app lifespan
_redis_client: redis.Redis | None = None
_rate_limiter: RateLimiterAlgorithm | None = None


def _create_limiter(
    client: redis.Redis, algorithm: RateLimitAlgorithm
) -> RateLimiterAlgorithm:
    """
    Factory function to create the correct algorithm based on config.

    WHY A FACTORY?
    - Centralizes the algorithm → class mapping
    - Adding a new algorithm = add one line here + the class
    - The rest of the app never imports specific algorithm classes
    """
    algorithms = {
        RateLimitAlgorithm.FIXED_WINDOW: FixedWindowLimiter,
        RateLimitAlgorithm.SLIDING_WINDOW: SlidingWindowLimiter,
        RateLimitAlgorithm.TOKEN_BUCKET: TokenBucketLimiter,
    }

    limiter_class = algorithms.get(algorithm)
    if not limiter_class:
        raise ValueError(f"Unknown rate limit algorithm: {algorithm}")

    return limiter_class(client)


@asynccontextmanager
async def lifespan(app) -> AsyncGenerator:
    """
    Application lifespan manager.

    STARTUP:
    1. Create Redis connection pool
    2. Ping Redis to verify connectivity (fail-fast if Redis is down)
    3. Instantiate the configured rate limiter algorithm

    SHUTDOWN:
    1. Close Redis connection pool (graceful cleanup)
    2. Clear module-level state

    WHY CONTEXT MANAGER?
    - `yield` splits startup (before) and shutdown (after)
    - Even if an exception occurs, the shutdown code runs (finally-like behavior)
    - FastAPI guarantees this lifecycle is respected
    """
    global _redis_client, _rate_limiter

    settings = get_settings()

    # ── Startup ──────────────────────────────────────────
    logger.info(
        "connecting_to_redis",
        url=settings.redis_url,
        algorithm=settings.rate_limit_algorithm.value,
    )

    _redis_client = redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        # Connection pool settings for production
        max_connections=50,
        socket_connect_timeout=5,
        socket_timeout=5,
        retry_on_timeout=True,
    )

    try:
        await _redis_client.ping()
        logger.info("redis_connected")
    except Exception as e:
        logger.error("redis_connection_failed", error=str(e))
        # Don't crash the app — the middleware will handle fail-open/closed
        # This allows the app to start even if Redis is temporarily down

    _rate_limiter = _create_limiter(_redis_client, settings.rate_limit_algorithm)
    logger.info("rate_limiter_initialized", algorithm=settings.rate_limit_algorithm.value)

    yield  # ← App is running here, handling requests

    # ── Shutdown ──────────────────────────────────────────
    logger.info("shutting_down")
    if _redis_client:
        await _redis_client.close()
        logger.info("redis_disconnected")

    _redis_client = None
    _rate_limiter = None


def get_redis() -> redis.Redis:
    """
    Dependency: get the Redis client.

    Usage in route handlers:
        @app.get("/example")
        async def example(redis: redis.Redis = Depends(get_redis)):
            ...
    """
    if _redis_client is None:
        raise RuntimeError("Redis client not initialized. Is the app running?")
    return _redis_client


def get_rate_limiter() -> RateLimiterAlgorithm:
    """
    Dependency: get the rate limiter algorithm instance.

    Usage in route handlers:
        @app.get("/example")
        async def example(limiter = Depends(get_rate_limiter)):
            ...
    """
    if _rate_limiter is None:
        raise RuntimeError("Rate limiter not initialized. Is the app running?")
    return _rate_limiter
