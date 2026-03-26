"""
Rate Limiter Middleware.

WHY MIDDLEWARE (not a dependency/decorator)?
    - Middleware intercepts EVERY request before it reaches any route handler
    - No need to add a decorator to every endpoint — it's automatic
    - Standard rate limit headers are set on ALL responses (even 200s)
    - The rate limit check happens before any business logic runs,
      saving compute time on rejected requests

HOW IT WORKS:
    1. Request comes in
    2. Extract client identifier (IP or API key)
    3. If API key present → validate it (401 if invalid/revoked)
    4. Look up the client's tier → get tier-specific limits
    5. Check the rate limit algorithm: is this client allowed?
    6. If YES → continue to route handler, add rate limit headers to response
    7. If NO → return 429 immediately, skip route handler entirely

TIERED RATE LIMITS:
    Clients with API keys get limits based on their tier:
    - Free tier:    100 requests / 60s (default)
    - Premium tier: 1000 requests / 60s
    Clients without API keys use the "free" tier limits.

STANDARD HEADERS (RFC 6585 / IETF draft-polli-ratelimit-headers):
    X-RateLimit-Limit:     Maximum requests per window
    X-RateLimit-Remaining: Requests left in this window
    X-RateLimit-Reset:     Seconds until the window resets
    Retry-After:           Seconds the client should wait (only on 429)

PROMETHEUS METRICS:
    Every rate limit decision increments a Prometheus counter
    (allowed, rejected, or error). This enables alerting and dashboards.

GRACEFUL DEGRADATION:
    If Redis is down, the middleware catches the exception and either:
    - Allows the request (fail-open) — prioritizes availability
    - Denies the request (fail-closed) — prioritizes safety
    This is configurable via RATE_LIMIT_FAIL_MODE environment variable.
    Default: fail-closed (deny all — safety over availability).
"""

import time

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import FailMode, get_settings
from app.dependencies import get_rate_limiter, get_redis
from app.routers.metrics import CHECK_DURATION, REQUEST_COUNTER
from app.utils.api_key_service import ApiKeyService
from app.utils.identifiers import get_client_ip, get_rate_limit_key

logger = structlog.get_logger()

# Paths that should NEVER be rate limited
# Health checks must always work (for load balancers, k8s probes, etc.)
# Metrics endpoint must always work (for Prometheus scraper)
# API key management endpoints use their own admin auth
EXCLUDED_PATHS = {
    "/health",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
    "/api/keys/verify",
    "/api/check",
}


class RateLimiterMiddleware(BaseHTTPMiddleware):
    """
    ASGI middleware that enforces rate limits on incoming requests.

    ENHANCED FEATURES (vs basic version):
    - API key validation: invalid/revoked keys → 401
    - Tiered rate limits: different limits per API key tier
    - Prometheus metrics: counters for each decision type
    - Fail-closed by default: denies requests when Redis is down
    """

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        """
        Intercept each request and apply rate limiting.

        FLOW:
        1. Skip excluded paths (health check, docs, metrics)
        2. If API key present → validate it (401 if invalid)
        3. Determine client tier → get (limit, window) for that tier
        4. Extract client identifier (Redis key)
        5. Call rate limiter algorithm
        6. If allowed: forward to handler, add headers
        7. If denied: return 429 with headers
        8. If Redis error: apply fail mode (open/closed)
        9. Record Prometheus metrics in all cases
        """
        # ── Skip excluded paths ──────────────────────────
        if request.url.path in EXCLUDED_PATHS:
            return await call_next(request)

        settings = get_settings()
        client_key = get_rate_limit_key(request)
        check_start = time.monotonic()

        try:
            # ── API Key Validation ───────────────────────
            # If the client provides an API key, validate it BEFORE rate limiting.
            # Invalid/revoked keys are rejected immediately with 401.
            api_key_header = request.headers.get("x-api-key")
            tier = "free"  # default tier for IP-only clients

            if api_key_header:
                redis_client = get_redis()
                key_service = ApiKeyService(redis_client)
                key_info = await key_service.validate_key(api_key_header)

                if key_info is None:
                    # Key doesn't exist or is revoked
                    logger.warning(
                        "invalid_api_key",
                        key_prefix=api_key_header[:12] if len(api_key_header) > 12 else api_key_header,
                        path=request.url.path,
                    )
                    REQUEST_COUNTER.labels(status="rejected").inc()
                    return JSONResponse(
                        status_code=401,
                        content={
                            "error": "invalid_api_key",
                            "message": "The provided API key is invalid or has been revoked.",
                        },
                    )

                tier = key_info.tier

            # ── Get tier-specific limits ─────────────────
            limit, window_seconds = settings.get_tier_limits(tier)

            # ── Check rate limit ─────────────────────────
            limiter = get_rate_limiter()
            result = await limiter.is_allowed(
                key=client_key,
                limit=limit,
                window_seconds=window_seconds,
            )

            # Record check duration for Prometheus histogram
            check_duration = time.monotonic() - check_start
            CHECK_DURATION.observe(check_duration)

            # ── Build standard rate limit headers ────────
            rate_limit_headers = {
                "X-RateLimit-Limit": str(result.limit),
                "X-RateLimit-Remaining": str(result.remaining),
                "X-RateLimit-Reset": str(int(result.reset_after)),
                "X-RateLimit-Tier": tier,
            }

            if not result.allowed:
                # ── REJECTED (429 Too Many Requests) ─────
                REQUEST_COUNTER.labels(status="rejected").inc()

                logger.warning(
                    "rate_limit_exceeded",
                    client_key=client_key,
                    tier=tier,
                    limit=result.limit,
                    current=result.current,
                    path=request.url.path,
                )

                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "rate_limit_exceeded",
                        "message": "Too many requests. Please retry after the specified time.",
                        "rate_limit": {
                            "limit": result.limit,
                            "remaining": result.remaining,
                            "reset_after": result.reset_after,
                            "current": result.current,
                            "tier": tier,
                        },
                    },
                    headers={
                        **rate_limit_headers,
                        # Retry-After tells clients exactly how long to wait
                        "Retry-After": str(int(result.reset_after)),
                    },
                )

            # ── ALLOWED — forward to route handler ───────
            REQUEST_COUNTER.labels(status="allowed").inc()
            response = await call_next(request)

            # Add rate limit headers to successful responses too
            # This lets clients monitor their usage proactively
            for header, value in rate_limit_headers.items():
                response.headers[header] = value

            return response

        except Exception as e:
            # Record the error in Prometheus
            REQUEST_COUNTER.labels(status="error").inc()
            check_duration = time.monotonic() - check_start
            CHECK_DURATION.observe(check_duration)

            # ── REDIS ERROR — graceful degradation ───────
            logger.error(
                "rate_limiter_error",
                error=str(e),
                error_type=type(e).__name__,
                client_key=client_key,
                path=request.url.path,
                fail_mode=settings.rate_limit_fail_mode.value,
            )

            if settings.rate_limit_fail_mode == FailMode.OPEN:
                # Fail-open: allow the request through
                # Better for user experience — they don't get blocked due to infra issues
                logger.warning("fail_open_allowing_request", client_key=client_key)
                response = await call_next(request)
                response.headers["X-RateLimit-Status"] = "unavailable"
                return response
            else:
                # Fail-closed: deny the request (DEFAULT)
                # Better for security — prevents potential abuse during outages
                logger.warning("fail_closed_denying_request", client_key=client_key)
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "service_unavailable",
                        "message": "Rate limiting service is temporarily unavailable.",
                    },
                    headers={"Retry-After": "30"},
                )
