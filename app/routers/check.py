"""
Rate Limiter Decision Engine Endpoint.

WHY A DEDICATED CHECK ENDPOINT?
    To use this service as a standalone microservice protecting OTHER
    microservices (Pattern 1), those services need a fast way to ask:
    "Should I allow this client?"

    This is inspired by Envoy's External Authorization API and
    Nginx's `auth_request` module.

    If the rate limit is allowed, it returns 200 OK.
    If the rate limit is exceeded, it returns 429 Too Many Requests.
    Downstream services or API Gateways can instantly enforce this.
"""

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.algorithms.base import RateLimiterAlgorithm
from app.config import Settings, get_settings
from app.dependencies import get_rate_limiter
from app.models.schemas import RateLimitInfo


class CheckRequest(BaseModel):
    """Payload for checking a rate limit."""
    
    client_id: str = Field(
        description="Unique identifier for the client (IP, User ID, or API Key)",
        json_schema_extra={"example": "user_12345"},
    )
    tier: str = Field(
        default="free",
        description="The tier limit to apply to this client (e.g., 'free' or 'premium')",
        json_schema_extra={"example": "premium"},
    )


def verify_internal_service(
    x_internal_key: str | None = Header(default=None, description="Shared secret for internal services"),
    settings: Settings = Depends(get_settings),
) -> str:
    """Ensure only our trusted internal microservices can call the Check endpoint."""
    if not x_internal_key or x_internal_key != settings.admin_api_key:
        raise HTTPException(
            status_code=403,
            detail="Forbidden. Invalid internal service key.",
        )
    return x_internal_key


router = APIRouter(prefix="/api/check", tags=["Decision Engine"])


@router.post(
    "",
    summary="Check Rate Limit (Decision Engine)",
    description=(
        "Used by other microservices to verify if a client should be allowed or rate limited. "
        "Returns 200 OK on success, or 429 Too Many Requests on failure, along with "
        "standard rate limit HTTP headers."
    ),
    responses={
        200: {"description": "Allowed"},
        429: {"description": "Rate Limit Exceeded"},
    },
)
async def check_rate_limit(
    request: CheckRequest,
    _auth: str = Depends(verify_internal_service),
    limiter: RateLimiterAlgorithm = Depends(get_rate_limiter),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Evaluate rate limit request autonomously without applying it to the current HTTP connection."""
    
    # Prefix the key specifically for decision engine clients
    # to avoid collisions with internal service rate limits
    decision_key = f"ext:{request.client_id}"
    
    # 1. Look up tier limits
    limit, window_seconds = settings.get_tier_limits(request.tier)
    
    # 2. Check algorithm
    result = await limiter.is_allowed(
        key=decision_key,
        limit=limit,
        window_seconds=window_seconds,
    )
    
    # 3. Prepare standard RFC headers
    headers = {
        "X-RateLimit-Limit": str(result.limit),
        "X-RateLimit-Remaining": str(result.remaining),
        "X-RateLimit-Reset": str(int(result.reset_after)),
        "X-RateLimit-Tier": request.tier,
    }
    
    content = {
        "allowed": result.allowed,
        "rate_limit": {
            "limit": result.limit,
            "remaining": result.remaining,
            "reset_after": result.reset_after,
            "current": result.current,
        }
    }
    
    if not result.allowed:
        headers["Retry-After"] = str(int(result.reset_after))
        return JSONResponse(
            status_code=429,
            content=content,
            headers=headers,
        )
        
    return JSONResponse(
        status_code=200,
        content=content,
        headers=headers,
    )
