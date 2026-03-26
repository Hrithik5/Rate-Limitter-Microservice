"""
API Key Management Endpoints.

WHY ADMIN-PROTECTED CRUD?
    API keys control access to the rate limiter. If anyone could create
    premium-tier keys, the rate limiter would be useless.

    Protection is via a master admin key (X-Admin-Key header).
    In production, replace this with proper OAuth2/JWT admin auth.

ENDPOINTS:
    POST   /api/keys         → Create a new API key
    GET    /api/keys         → List all API keys
    DELETE /api/keys/{key}   → Revoke an API key
    GET    /api/keys/verify  → Verify an API key (public)
"""

import redis.asyncio as redis
import structlog
from fastapi import APIRouter, Depends, Header, HTTPException

from app.config import get_settings
from app.dependencies import get_redis
from app.models.schemas import (
    ApiKeyCreateRequest,
    ApiKeyListResponse,
    ApiKeyResponse,
    ApiKeyVerifyResponse,
    StatusResponse,
)
from app.utils.api_key_service import ApiKeyService

logger = structlog.get_logger()

router = APIRouter(prefix="/api/keys", tags=["API Key Management"])


def _get_key_service(redis_client: redis.Redis = Depends(get_redis)) -> ApiKeyService:
    """Dependency: create an ApiKeyService with the current Redis client."""
    return ApiKeyService(redis_client)


def _verify_admin(x_admin_key: str = Header(..., description="Admin API key")) -> str:
    """
    Dependency: verify the admin key.

    WHY A SEPARATE DEPENDENCY?
    - Reusable across all admin endpoints
    - FastAPI auto-documents the header requirement in Swagger
    - Fails with 403 before any business logic runs

    WHY HEADER (not query param)?
    - Headers aren't logged in access logs (query params often are)
    - Headers aren't stored in browser history
    - Follows the Authorization header pattern
    """
    settings = get_settings()
    if x_admin_key != settings.admin_api_key:
        raise HTTPException(
            status_code=403,
            detail="Invalid admin key. Provide a valid X-Admin-Key header.",
        )
    return x_admin_key


@router.post(
    "",
    response_model=ApiKeyResponse,
    summary="Create API Key",
    description="Create a new API key with the specified tier. Requires admin authentication.",
    status_code=201,
)
async def create_api_key(
    body: ApiKeyCreateRequest,
    _admin: str = Depends(_verify_admin),
    service: ApiKeyService = Depends(_get_key_service),
) -> ApiKeyResponse:
    """
    Create a new API key.

    FLOW:
    1. Verify admin key (dependency)
    2. Validate tier name against configured tiers
    3. Generate key + store in Redis
    4. Return the key (IMPORTANT: this is the ONLY time the full key is shown)

    WHY RETURN THE KEY ONLY ONCE?
    Following the Stripe pattern — the key is shown once at creation.
    If lost, the user must create a new one. This reduces the window
    for key leakage (no "show key" endpoint to hack).
    """
    settings = get_settings()
    valid_tiers = list(settings.rate_limit_tiers.keys())

    if body.tier not in valid_tiers:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid tier '{body.tier}'. Valid tiers: {valid_tiers}",
        )

    info = await service.create_key(name=body.name, tier=body.tier)

    return ApiKeyResponse(
        key=info.key,
        name=info.name,
        tier=info.tier,
        active=info.active,
        created_at=info.created_at,
        message="API key created successfully. Save this key — it won't be shown again.",
    )


@router.get(
    "",
    response_model=ApiKeyListResponse,
    summary="List API Keys",
    description="List all registered API keys. Requires admin authentication.",
)
async def list_api_keys(
    _admin: str = Depends(_verify_admin),
    service: ApiKeyService = Depends(_get_key_service),
) -> ApiKeyListResponse:
    """
    List all API keys with their metadata.

    SECURITY NOTE: Keys are partially masked in the response.
    Full keys are only shown at creation time.
    """
    keys = await service.list_keys()

    return ApiKeyListResponse(
        keys=[
            ApiKeyResponse(
                key=f"{k.key[:12]}...{k.key[-4:]}",  # Mask key for security
                name=k.name,
                tier=k.tier,
                active=k.active,
                created_at=k.created_at,
            )
            for k in keys
        ],
        total=len(keys),
    )


@router.delete(
    "/{key}",
    response_model=StatusResponse,
    summary="Revoke API Key",
    description="Revoke (deactivate) an API key. Requires admin authentication.",
)
async def revoke_api_key(
    key: str,
    _admin: str = Depends(_verify_admin),
    service: ApiKeyService = Depends(_get_key_service),
) -> StatusResponse:
    """
    Revoke an API key (soft-delete).

    The key remains in Redis but is marked as inactive.
    Requests using this key will receive 401 Unauthorized.
    """
    revoked = await service.revoke_key(key)

    if not revoked:
        raise HTTPException(status_code=404, detail="API key not found.")

    return StatusResponse(status="revoked", message=f"API key {key[:12]}... has been revoked.")


@router.get(
    "/verify",
    response_model=ApiKeyVerifyResponse,
    summary="Verify API Key",
    description="Check if an API key is valid and active. Public endpoint (no admin key required).",
)
async def verify_api_key(
    x_api_key: str = Header(..., description="The API key to verify"),
    service: ApiKeyService = Depends(_get_key_service),
) -> ApiKeyVerifyResponse:
    """
    Public endpoint to verify if an API key is valid.

    WHY PUBLIC?
    Clients should be able to check if their key is valid without
    needing admin access. This is useful for:
    - SDK health checks
    - Client-side validation before making requests
    - Debugging "why am I getting 401?"
    """
    info = await service.validate_key(x_api_key)

    if not info:
        return ApiKeyVerifyResponse(
            valid=False,
            tier=None,
            message="API key is invalid or has been revoked.",
        )

    return ApiKeyVerifyResponse(
        valid=True,
        tier=info.tier,
        message=f"API key is valid. Tier: {info.tier}.",
    )
