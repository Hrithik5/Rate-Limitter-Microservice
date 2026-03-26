"""
Pydantic response models (schemas).

WHY TYPED RESPONSE MODELS?
- Consistency: every API response has the same structure
- Documentation: FastAPI auto-generates OpenAPI/Swagger docs from these models
- Validation: impossible to accidentally return malformed responses
- Client SDKs: typed responses can be used to auto-generate client libraries
"""

from pydantic import BaseModel, Field


class RateLimitInfo(BaseModel):
    """
    Rate limit status information returned in API responses.
    
    Maps directly to standard rate limit response headers:
    - X-RateLimit-Limit → limit
    - X-RateLimit-Remaining → remaining
    - X-RateLimit-Reset → reset_after
    """

    limit: int = Field(description="Maximum requests allowed in the window")
    remaining: int = Field(description="Requests remaining in the current window")
    reset_after: float = Field(description="Seconds until the rate limit resets")
    current: int = Field(description="Current request count in the window")


class HealthResponse(BaseModel):
    """Health check response."""

    status: str = Field(description="Service health status")
    service: str = Field(description="Service name")
    redis_connected: bool = Field(description="Whether Redis is reachable")
    algorithm: str = Field(description="Active rate limiting algorithm")
    version: str = Field(default="1.0.0", description="Service version")


class RateLimitExceededResponse(BaseModel):
    """Response body when rate limit is exceeded (HTTP 429)."""

    error: str = Field(default="rate_limit_exceeded")
    message: str = Field(
        default="Too many requests. Please retry after the specified time."
    )
    rate_limit: RateLimitInfo


class DemoResponse(BaseModel):
    """Response for the demo endpoint."""

    message: str
    request_id: str = Field(description="Unique identifier for this request")
    rate_limit: RateLimitInfo


class StatusResponse(BaseModel):
    """Generic status response."""

    status: str
    message: str


# ── API Key Management Schemas ─────────────────────────────


class ApiKeyCreateRequest(BaseModel):
    """
    Request body for creating a new API key.

    WHY EXPLICIT TIER FIELD?
    - Forces the admin to choose a tier at creation time
    - Default is "free" — new keys start with the lowest limits
    - Prevents accidental creation of unlimited keys
    """

    name: str = Field(
        description="Human-readable name for this key (e.g., 'My App', 'Partner X')",
        min_length=1,
        max_length=100,
    )
    tier: str = Field(
        default="free",
        description="Rate limit tier for this key. Options: 'free', 'premium'",
    )


class ApiKeyResponse(BaseModel):
    """Response when an API key is created or listed."""

    key: str = Field(description="The API key (full on create, masked on list)")
    name: str = Field(description="Human-readable key name")
    tier: str = Field(description="Rate limit tier")
    active: bool = Field(description="Whether the key is active")
    created_at: str = Field(default="", description="ISO timestamp of creation")
    message: str | None = Field(default=None, description="Optional status message")


class ApiKeyListResponse(BaseModel):
    """Response for listing all API keys."""

    keys: list[ApiKeyResponse]
    total: int = Field(description="Total number of registered keys")


class ApiKeyVerifyResponse(BaseModel):
    """Response for API key verification."""

    valid: bool = Field(description="Whether the key is valid and active")
    tier: str | None = Field(description="Tier of the key (if valid)")
    message: str
