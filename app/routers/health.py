"""
Health check router.

WHY A HEALTH ENDPOINT?
    Every production service needs a health check for:
    - Load balancers (ALB, Nginx) — to know if the instance is healthy
    - Container orchestration (Kubernetes, ECS) — for liveness/readiness probes
    - Monitoring systems — to alert when the service is down
    - Manual debugging — quick way to check if everything is working

    The health endpoint checks:
    1. The app itself is running (implicit — if it responds, it's alive)
    2. Redis connectivity (critical dependency)

WHY IS THIS EXCLUDED FROM RATE LIMITING?
    If the health endpoint is rate-limited, the load balancer might think
    the service is down (429 ≠ 200) and stop sending traffic, causing a cascading failure.
"""

import redis.asyncio as redis
import structlog
from fastapi import APIRouter, Depends

from app.config import get_settings
from app.dependencies import get_redis
from app.models.schemas import HealthResponse

logger = structlog.get_logger()

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Health Check",
    description="Check if the service and its dependencies are healthy.",
)
async def health_check(redis_client: redis.Redis = Depends(get_redis)) -> HealthResponse:
    """
    Health check endpoint.

    Tests Redis connectivity by sending a PING command.
    Returns 200 even if Redis is down — because the APP is healthy,
    just the dependency isn't. The `redis_connected` flag tells the caller
    what's actually going on.

    WHY NOT RETURN 503 WHEN REDIS IS DOWN?
    - The app can still run in fail-open mode without Redis
    - Returning 503 would cause the load balancer to remove this instance
    - A separate readiness probe (in k8s) can check redis_connected for routing decisions
    """
    settings = get_settings()
    redis_ok = False

    try:
        await redis_client.ping()
        redis_ok = True
    except Exception as e:
        logger.warning("health_check_redis_failed", error=str(e))

    return HealthResponse(
        status="healthy" if redis_ok else "degraded",
        service=settings.app_name,
        redis_connected=redis_ok,
        algorithm=settings.rate_limit_algorithm.value,
        version="1.0.0",
    )
