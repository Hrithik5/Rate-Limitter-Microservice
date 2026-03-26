"""
API Key Management Service.

WHY A DEDICATED SERVICE?
    API key management is a cross-cutting concern:
    - The middleware needs to VALIDATE keys (on every request)
    - Admin endpoints need to CREATE/REVOKE keys
    - Putting this in a service layer avoids duplicating logic

HOW KEYS ARE STORED IN REDIS:
    Key:   "apikey:{the_actual_key}"
    Value: JSON string with metadata:
        {
            "key": "sk_live_abc123...",
            "tier": "premium",
            "name": "My App",
            "active": true,
            "created_at": "2024-01-01T00:00:00Z"
        }

    WHY REDIS (not a database)?
    - API key lookups happen on EVERY request — must be fast (<1ms)
    - Redis is already our dependency for rate limiting
    - For a standalone rate limiter, Redis is sufficient
    - If you need complex key management (roles, permissions, rotation),
      consider PostgreSQL + Redis cache

KEY FORMAT:
    "sk_live_{random_hex}" — inspired by Stripe's key format.
    - "sk_" prefix: identifies it as a secret key
    - "live_": distinguishes from test keys (future)
    - 32-char hex: 128 bits of entropy (brute-force resistant)
"""

import json
import secrets
from datetime import datetime, timezone
from dataclasses import dataclass

import structlog
import redis.asyncio as redis

logger = structlog.get_logger()


@dataclass
class ApiKeyInfo:
    """
    Represents a registered API key and its metadata.

    WHY A DATACLASS?
    - Type safety: fields are documented and typed
    - Easy conversion to/from JSON for Redis storage
    - Not frozen because we may deactivate keys in place
    """

    key: str
    tier: str
    name: str
    active: bool
    created_at: str

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "tier": self.tier,
            "name": self.name,
            "active": self.active,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ApiKeyInfo":
        return cls(
            key=data["key"],
            tier=data["tier"],
            name=data["name"],
            active=data.get("active", True),
            created_at=data.get("created_at", ""),
        )


class ApiKeyService:
    """
    Service for managing API keys in Redis.

    RESPONSIBILITIES:
    - Generate cryptographically secure keys
    - Store/retrieve key metadata from Redis
    - Validate keys on every request (must be fast!)
    - Revoke keys (soft-delete: mark as inactive)

    WHY NOT HARD-DELETE?
    Soft-delete (active=false) preserves audit trail and prevents
    accidental re-creation of the same key. The key still exists
    in Redis but is treated as invalid.
    """

    # Redis key prefix for API key storage (separate from rate limit keys)
    KEY_PREFIX = "apikey:meta:"
    # Redis set to track all API keys (for listing)
    INDEX_KEY = "apikey:index"

    def __init__(self, redis_client: redis.Redis) -> None:
        self.redis = redis_client

    @staticmethod
    def generate_key() -> str:
        """
        Generate a new API key.

        FORMAT: sk_live_{32_hex_chars}
        ENTROPY: 128 bits (secrets.token_hex(16))

        WHY secrets.token_hex instead of uuid4?
        - secrets module is designed for cryptographic security
        - uuid4 has known formatting that reduces effective entropy
        - token_hex(16) = 32 hex chars = 128 bits of pure randomness
        """
        return f"sk_live_{secrets.token_hex(16)}"

    async def create_key(self, name: str, tier: str = "free") -> ApiKeyInfo:
        """
        Create and store a new API key.

        FLOW:
        1. Generate a cryptographically secure key
        2. Create metadata (tier, name, timestamp)
        3. Store in Redis as JSON
        4. Add to the index set (for listing all keys)
        5. Return the key info (including the key itself — only time it's shown)
        """
        key = self.generate_key()
        now = datetime.now(timezone.utc).isoformat()

        info = ApiKeyInfo(
            key=key,
            tier=tier,
            name=name,
            active=True,
            created_at=now,
        )

        # Store key metadata
        redis_key = f"{self.KEY_PREFIX}{key}"
        await self.redis.set(redis_key, json.dumps(info.to_dict()))

        # Add to index for listing
        await self.redis.sadd(self.INDEX_KEY, key)

        logger.info("api_key_created", name=name, tier=tier, key_prefix=key[:12])
        return info

    async def validate_key(self, key: str) -> ApiKeyInfo | None:
        """
        Validate an API key and return its metadata.

        PERFORMANCE:
        This is called on EVERY request with an API key header.
        Redis GET is O(1) and typically <1ms — acceptable for hot path.

        Returns None if the key doesn't exist or is revoked.
        """
        redis_key = f"{self.KEY_PREFIX}{key}"
        data = await self.redis.get(redis_key)

        if not data:
            return None

        info = ApiKeyInfo.from_dict(json.loads(data))

        # Revoked keys are stored but inactive
        if not info.active:
            return None

        return info

    async def revoke_key(self, key: str) -> bool:
        """
        Revoke an API key (soft-delete).

        WHY SOFT-DELETE?
        - Audit trail: we can see which keys were revoked and when
        - Prevents the key from being accidentally re-registered
        - Rate limit data for this key is kept (useful for forensics)

        Returns True if the key was found and revoked, False if not found.
        """
        redis_key = f"{self.KEY_PREFIX}{key}"
        data = await self.redis.get(redis_key)

        if not data:
            return False

        info = ApiKeyInfo.from_dict(json.loads(data))
        info.active = False
        await self.redis.set(redis_key, json.dumps(info.to_dict()))

        logger.info("api_key_revoked", key_prefix=key[:12])
        return True

    async def list_keys(self) -> list[ApiKeyInfo]:
        """
        List all registered API keys.

        WHY USE AN INDEX SET?
        - SCAN with pattern matching ("apikey:meta:*") is O(N) over all keys
        - A dedicated index set (SMEMBERS) returns only API key IDs
        - Much faster when Redis has millions of other keys

        SECURITY: This returns full key info. In production, consider
        masking keys (show only first 8 chars) for admin UI display.
        """
        members = await self.redis.smembers(self.INDEX_KEY)
        keys = []

        for key in members:
            redis_key = f"{self.KEY_PREFIX}{key}"
            data = await self.redis.get(redis_key)
            if data:
                keys.append(ApiKeyInfo.from_dict(json.loads(data)))

        return keys
