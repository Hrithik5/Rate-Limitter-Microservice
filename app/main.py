"""
FastAPI application entrypoint.

WHY IS THIS THE ENTRYPOINT?
    This file wires together all the pieces:
    - Lifespan (startup/shutdown for Redis)
    - Middleware (rate limiting)
    - Routers (health, demo)
    - CORS (Cross-Origin Resource Sharing)
    - Exception handlers
    - Structured logging configuration

    It's intentionally kept thin — no business logic here.
    Each concern is in its own module; this file just assembles them.

STRUCTURED LOGGING SETUP:
    We configure structlog here (once, at import time) so that ALL modules
    get the same logging configuration. JSON format in production for
    log aggregators; human-readable console format in development.
"""

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import LogFormat, get_settings
from app.dependencies import lifespan
from app.middleware.rate_limiter import RateLimiterMiddleware
from app.routers import api_keys, demo, health, metrics, check

# ── Configure Structured Logging ───────────────────────────
# This MUST happen before any logger is created
settings = get_settings()

shared_processors = [
    structlog.contextvars.merge_contextvars,
    structlog.processors.add_log_level,
    structlog.processors.StackInfoRenderer(),
    structlog.processors.TimeStamper(fmt="iso"),
]

import logging

if settings.log_format == LogFormat.JSON:
    # Production: JSON logs for ELK/Datadog/CloudWatch
    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
else:
    # Development: colored, human-readable console output
    structlog.configure(
        processors=[
            *shared_processors,
            structlog.dev.ConsoleRenderer(colors=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

logger = structlog.get_logger()

# ── Create FastAPI App ─────────────────────────────────────
app = FastAPI(
    title="Rate Limiter Service",
    description=(
        "A production-grade rate limiting service built with FastAPI and Redis. "
        "Supports Fixed Window, Sliding Window Counter, and Token Bucket algorithms."
    ),
    version="1.0.0",
    # Lifespan manages Redis connection lifecycle
    lifespan=lifespan,
    # Custom docs metadata
    docs_url="/docs",
    redoc_url="/redoc",
)

# ── CORS Middleware ────────────────────────────────────────
# WHY CORS?
# If any web frontend calls this API, the browser enforces CORS.
# Without this middleware, all cross-origin requests would be blocked.
# In production, restrict `allow_origins` to your actual frontend domains.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # TODO: restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Rate Limiter Middleware ────────────────────────────────
# This MUST be added AFTER CORS middleware.
# Middleware executes in REVERSE order of addition:
# Request → RateLimiter → CORS → Route Handler
# Response → Route Handler → CORS → RateLimiter
app.add_middleware(RateLimiterMiddleware)

# ── Include Routers ────────────────────────────────────────
app.include_router(health.router)
app.include_router(demo.router)
app.include_router(api_keys.router)
app.include_router(metrics.router)
app.include_router(check.router)


# ── Root Endpoint ──────────────────────────────────────────
@app.get("/", tags=["Root"])
async def root():
    """
    Root endpoint — provides a welcome message and links to docs.
    Useful for quick "is it alive" checks and discoverability.
    """
    return {
        "service": "Rate Limiter Service",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
        "demo": "/api/demo",
        "metrics": "/metrics",
        "api_keys": "/api/keys",
    }
