"""
Demo endpoints for testing rate limiting.

WHY DEMO ENDPOINTS?
    These exist to:
    1. Verify rate limiting is working without needing a real backend
    2. Demonstrate how rate limit headers are returned on responses
    3. Provide interactive testing via Swagger UI (/docs)
    4. Serve as documentation for how the rate limiter behaves

    In production, you'd replace these with your actual API routes.
    The rate limiter middleware applies automatically to all routes.
"""

import uuid

import structlog
from fastapi import APIRouter, Depends, Request

from app.algorithms.base import RateLimiterAlgorithm
from app.config import get_settings
from app.dependencies import get_rate_limiter
from app.models.schemas import DemoResponse, RateLimitInfo, StatusResponse
from app.utils.identifiers import get_client_ip, get_rate_limit_key

logger = structlog.get_logger()

router = APIRouter(prefix="/api", tags=["Demo"])


@router.get(
    "/demo",
    response_model=DemoResponse,
    summary="Demo Endpoint",
    description="A sample endpoint protected by the rate limiter. "
    "Hit this rapidly to see rate limiting in action.",
)
async def demo_endpoint(
    request: Request,
    limiter: RateLimiterAlgorithm = Depends(get_rate_limiter),
) -> DemoResponse:
    """
    Demo endpoint that shows rate limit status.

    The rate limit check happens in the MIDDLEWARE (before this code runs).
    If you see this response, the request was ALLOWED.

    This endpoint additionally reads the rate limit state to show the
    current status in the response body — useful for debugging.
    """
    settings = get_settings()
    client_key = get_rate_limit_key(request)

    # Read current rate limit state (informational only — check already happened in middleware)
    result = await limiter.is_allowed(
        key=client_key,
        limit=settings.rate_limit_default_limit,
        window_seconds=settings.rate_limit_default_window_seconds,
    )

    return DemoResponse(
        message="Request successful! You are within the rate limit.",
        request_id=str(uuid.uuid4()),
        rate_limit=RateLimitInfo(
            limit=result.limit,
            remaining=result.remaining,
            reset_after=result.reset_after,
            current=result.current,
        ),
    )


@router.get(
    "/demo/slow",
    response_model=DemoResponse,
    summary="Slow Demo Endpoint",
    description="A slower endpoint to simulate expensive operations. "
    "Same rate limit applies.",
)
async def slow_demo_endpoint(request: Request) -> DemoResponse:
    """
    Simulates a slower endpoint.

    WHY?
    - Tests that rate limiting works correctly even for slow endpoints
    - Demonstrates that the rate limit check happens BEFORE the slow work
    - If the request is rejected, the slow work never executes (saving resources)
    """
    import asyncio

    await asyncio.sleep(0.5)  # Simulate 500ms of work

    return DemoResponse(
        message="Slow request completed!",
        request_id=str(uuid.uuid4()),
        rate_limit=RateLimitInfo(
            limit=0, remaining=0, reset_after=0, current=0  # Simplified
        ),
    )


@router.get(
    "/info",
    response_model=StatusResponse,
    summary="Service Info",
    description="Get current rate limiter configuration information.",
)
async def service_info(request: Request) -> StatusResponse:
    """
    Returns current rate limiter configuration.
    Useful for clients to understand the rate limit policy.
    """
    settings = get_settings()
    client_ip = get_client_ip(request)

    return StatusResponse(
        status="active",
        message=(
            f"Rate limiter is active. "
            f"Algorithm: {settings.rate_limit_algorithm.value}, "
            f"Limit: {settings.rate_limit_default_limit} requests / "
            f"{settings.rate_limit_default_window_seconds}s. "
            f"Your IP: {client_ip}"
        ),
    )
