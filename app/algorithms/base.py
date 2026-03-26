"""
Abstract base class for all rate limiting algorithms.

WHY A BASE CLASS?
- Strategy Pattern: all algorithms share the same interface, so the middleware
  doesn't care which algorithm is active — it just calls `is_allowed()`.
- Swappable at runtime: change the algorithm via a single config value.
- Testable: each algorithm can be tested independently against the same interface.
- Open/Closed Principle: add new algorithms without modifying existing code.

INTERFACE CONTRACT:
- is_allowed(key, limit, window) → RateLimitResult
  - key: unique identifier for the client (IP, API key, etc.)
  - limit: maximum number of requests allowed in the window
  - window: time window in seconds
  - Returns a RateLimitResult with: allowed (bool), remaining (int), reset_after (float), limit (int)
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass

import redis.asyncio as redis


@dataclass(frozen=True)
class RateLimitResult:
    """
    Immutable result of a rate limit check.

    WHY A DATACLASS?
    - Clear, typed structure for the result
    - frozen=True makes it immutable — once created, it can't be accidentally modified
    - Self-documenting: every field has a clear purpose

    Fields:
        allowed:     Whether the request should be permitted
        limit:       The maximum number of requests in the window
        remaining:   How many requests the client has left
        reset_after: Seconds until the rate limit window resets
        current:     Current count of requests in the window
    """

    allowed: bool
    limit: int
    remaining: int
    reset_after: float
    current: int


class RateLimiterAlgorithm(ABC):
    """
    Abstract base class for rate limiting algorithms.

    All algorithms receive a Redis client in their constructor because:
    - Rate limiting MUST be centralized (not in-memory) for multi-instance deployments
    - Redis provides atomic operations needed for correct counting under concurrency
    - Connection is injected (not created) for testability (can inject fake Redis)
    """

    def __init__(self, redis_client: redis.Redis) -> None:
        self.redis = redis_client

    @abstractmethod
    async def is_allowed(
        self,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        """
        Check if a request is allowed under the rate limit.

        Args:
            key: Unique identifier for the rate limit bucket (e.g., "rl:192.168.1.1")
            limit: Maximum allowed requests in the window
            window_seconds: Duration of the rate limit window in seconds

        Returns:
            RateLimitResult with the decision and metadata for response headers
        """
        ...

    @abstractmethod
    async def reset(self, key: str) -> None:
        """
        Reset the rate limit counter for a specific key.

        Useful for:
        - Admin endpoints to unblock a client
        - Testing
        - Handling special cases (e.g., after payment)
        """
        ...
