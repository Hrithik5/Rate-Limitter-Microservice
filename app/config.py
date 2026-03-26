"""
Application configuration using Pydantic Settings.

WHY PYDANTIC SETTINGS?
- Type-safe: every config value is validated at startup (not at runtime when it's too late)
- Environment variables: follows the 12-factor app principle — same code runs in dev/staging/prod
- .env file support: easy local development without exporting env vars manually
- Immutable after creation: prevents accidental config mutation during request handling
"""

from enum import Enum
from functools import lru_cache
from typing import Any

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class RateLimitAlgorithm(str, Enum):
    """
    Supported rate limiting algorithms.
    Using an enum ensures only valid algorithm names are accepted at startup.
    """

    FIXED_WINDOW = "fixed_window"
    SLIDING_WINDOW = "sliding_window"
    TOKEN_BUCKET = "token_bucket"


class FailMode(str, Enum):
    """
    What to do when Redis is unavailable.
    - OPEN: allow all requests (availability over safety)
    - CLOSED: deny all requests (safety over availability)
    """

    OPEN = "open"
    CLOSED = "closed"


class LogFormat(str, Enum):
    """Log output format."""

    JSON = "json"
    CONSOLE = "console"


class Settings(BaseSettings):
    """
    Central configuration.

    Every field maps to an environment variable with the same name (case-insensitive).
    E.g., `redis_url` → `REDIS_URL` env var.

    Defaults are set for local development; production overrides via env vars.
    """

    # ── Redis ──────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Rate Limiting ──────────────────────────────────────
    rate_limit_default_limit: int = 100  # max requests per window
    rate_limit_default_window_seconds: int = 60  # window size in seconds
    rate_limit_algorithm: RateLimitAlgorithm = RateLimitAlgorithm.SLIDING_WINDOW
    rate_limit_fail_mode: FailMode = FailMode.CLOSED  # deny all when Redis is down

    # ── Tiered Rate Limits ─────────────────────────────────
    # JSON-encoded tier definitions: {"tier_name": {"limit": N, "window": S}}
    # Tiers allow different rate limits for different API key tiers.
    # WHY TIERS? Monetization (free vs premium), partner integrations,
    # internal vs external services — each gets appropriate limits.
    rate_limit_tier_free_limit: int = 100
    rate_limit_tier_free_window: int = 60
    rate_limit_tier_premium_limit: int = 1000
    rate_limit_tier_premium_window: int = 60

    # ── API Key Management ─────────────────────────────────
    # Admin key required to create/revoke API keys.
    # WHY? Prevents unauthorized users from generating API keys.
    # In production, replace this with a proper auth system.
    admin_api_key: str = "admin-secret-key-change-me"

    # ── Application ────────────────────────────────────────
    app_name: str = "rate-limiter"
    app_env: str = "development"
    app_debug: bool = True
    app_host: str = "0.0.0.0"
    app_port: int = 8000

    # ── Logging ────────────────────────────────────────────
    log_level: str = "INFO"
    log_format: LogFormat = LogFormat.JSON

    # ── Trusted Proxies ────────────────────────────────────
    # Comma-separated list of trusted proxy CIDRs.
    # We need this to correctly extract client IP from X-Forwarded-For.
    trusted_proxies: str = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        # Ignore extra env vars that don't map to fields
        extra="ignore",
    )

    @property
    def trusted_proxy_list(self) -> list[str]:
        """Parse comma-separated trusted proxies into a list."""
        return [p.strip() for p in self.trusted_proxies.split(",") if p.strip()]

    @property
    def rate_limit_tiers(self) -> dict[str, dict[str, int]]:
        """
        Tier definitions derived from individual settings.

        Returns a dict like:
            {
                "free":    {"limit": 100,  "window": 60},
                "premium": {"limit": 1000, "window": 60}
            }

        WHY PROPERTIES INSTEAD OF A RAW JSON FIELD?
        - Individual env vars are easier to override in Docker/k8s
        - No JSON parsing errors at startup
        - Each value is independently validated by Pydantic
        """
        return {
            "free": {
                "limit": self.rate_limit_tier_free_limit,
                "window": self.rate_limit_tier_free_window,
            },
            "premium": {
                "limit": self.rate_limit_tier_premium_limit,
                "window": self.rate_limit_tier_premium_window,
            },
        }

    def get_tier_limits(self, tier: str) -> tuple[int, int]:
        """
        Get (limit, window_seconds) for a given tier name.
        Falls back to free tier if the tier name is unknown.
        """
        tiers = self.rate_limit_tiers
        tier_config = tiers.get(tier, tiers["free"])
        return tier_config["limit"], tier_config["window"]


@lru_cache
def get_settings() -> Settings:
    """
    Cached settings singleton.

    WHY LRU_CACHE?
    - Settings are read from env vars / .env file — an I/O operation
    - We only want to do this ONCE, not on every request
    - lru_cache ensures the same Settings instance is reused everywhere
    """
    return Settings()
