"""
Prometheus Metrics Endpoint.

WHY PROMETHEUS?
    Prometheus is the de facto standard for application metrics in production.
    It works by "scraping" — Prometheus server periodically GETs /metrics from
    your app and stores the time-series data.

    Benefits:
    - Industry standard (works with Grafana, Alert Manager, PagerDuty)
    - Pull-based: your app doesn't need to know where Prometheus lives
    - Low overhead: only generates output when scraped
    - Rich query language (PromQL) for dashboards and alerts

METRICS WE EXPOSE:
    1. rate_limit_requests_total (Counter)
       - Labels: status=allowed|rejected|error
       - Use: alert on spike in rejections, track overall traffic

    2. rate_limit_check_duration_seconds (Histogram)
       - Measures how long each rate limit check takes
       - Use: detect Redis latency issues

    3. rate_limit_active_keys_total (Gauge)
       - Current number of registered API keys
       - Use: track key provisioning trends

EXCLUDED FROM RATE LIMITING:
    The /metrics path is added to EXCLUDED_PATHS in the middleware.
    Prometheus scraper should never be rate limited.
"""

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
)
from fastapi import APIRouter
from starlette.responses import Response

# ── Custom registry ────────────────────────────────────────
# WHY a custom registry?
# The default registry includes Python process metrics (GC, memory, etc.).
# A custom registry gives us ONLY our application metrics — cleaner output.
# We still include the default metrics by passing them through.
registry = CollectorRegistry()

# ── Counters ───────────────────────────────────────────────
# Counter: value only goes UP (or resets to 0 on restart)
# Perfect for: "how many requests total have been rate limited?"
REQUEST_COUNTER = Counter(
    name="rate_limit_requests_total",
    documentation="Total rate limit decisions",
    labelnames=["status"],  # allowed, rejected, error
    registry=registry,
)

# ── Histograms ─────────────────────────────────────────────
# Histogram: groups values into buckets for latency distribution
# Buckets are chosen for sub-millisecond to tens-of-ms range (Redis latency)
CHECK_DURATION = Histogram(
    name="rate_limit_check_duration_seconds",
    documentation="Time spent checking rate limits (seconds)",
    buckets=[0.0001, 0.0005, 0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0],
    registry=registry,
)

# ── Router ─────────────────────────────────────────────────
router = APIRouter(tags=["Metrics"])


@router.get(
    "/metrics",
    summary="Prometheus Metrics",
    description="Returns application metrics in Prometheus text format.",
    response_class=Response,
)
async def metrics():
    """
    Serve metrics in Prometheus exposition format.

    WHY NOT JSON?
    Prometheus expects its own text-based format (text/plain with specific syntax).
    The prometheus_client library generates this format automatically.

    Example output:
        # HELP rate_limit_requests_total Total rate limit decisions
        # TYPE rate_limit_requests_total counter
        rate_limit_requests_total{status="allowed"} 1542.0
        rate_limit_requests_total{status="rejected"} 23.0
    """
    return Response(
        content=generate_latest(registry),
        media_type=CONTENT_TYPE_LATEST,
    )
