"""
Integration tests for the Rate Limiter API.

TESTING STRATEGY:
    These tests exercise the FULL request → middleware → rate check → response flow.
    They use FastAPI's async test client with fakeredis injected.
    
    We test:
    1. Successful requests return rate limit headers
    2. Exceeding the limit returns 429 with proper headers
    3. Health endpoint works and is not rate limited
    4. Root endpoint works
    5. Rate limit headers are consistent
    6. API key creation, validation, and revocation
    7. Tiered rate limits (free vs premium)
    8. Prometheus metrics endpoint
    9. Invalid API key returns 401
"""

import pytest


class TestHealthEndpoint:
    """Tests for the health check endpoint."""

    async def test_health_returns_200(self, client):
        """Health check should always return 200."""
        response = await client.get("/health")
        assert response.status_code == 200

    async def test_health_contains_required_fields(self, client):
        """Health response should include all required fields."""
        response = await client.get("/health")
        data = response.json()
        assert "status" in data
        assert "service" in data
        assert "redis_connected" in data
        assert "algorithm" in data

    async def test_health_not_rate_limited(self, client):
        """Health endpoint should NEVER be rate limited."""
        for _ in range(200):  # Way more than any reasonable limit
            response = await client.get("/health")
            assert response.status_code == 200


class TestRootEndpoint:
    """Tests for the root endpoint."""

    async def test_root_returns_200(self, client):
        """Root endpoint should return service info."""
        response = await client.get("/")
        assert response.status_code == 200
        data = response.json()
        assert "service" in data
        assert "docs" in data


class TestRateLimiting:
    """Tests for rate limiting behavior."""

    async def test_request_includes_rate_limit_headers(self, client):
        """Every response should include rate limit headers."""
        response = await client.get("/api/demo")
        assert response.status_code == 200
        assert "x-ratelimit-limit" in response.headers
        assert "x-ratelimit-remaining" in response.headers
        assert "x-ratelimit-reset" in response.headers

    async def test_rate_limit_enforced(self, client):
        """After exceeding the limit, requests should get 429."""
        limit = 100  # default free tier
        statuses = []

        for _ in range(limit + 5):
            response = await client.get("/api/demo")
            statuses.append(response.status_code)

        assert 429 in statuses, "Expected at least one 429 response"
        ok_count = statuses.count(200)
        assert ok_count > 0, "Expected some 200 responses"

    async def test_429_response_has_retry_after(self, client):
        """429 responses should include Retry-After header."""
        for _ in range(110):
            response = await client.get("/api/demo")

        response = await client.get("/api/demo")
        if response.status_code == 429:
            assert "retry-after" in response.headers
            data = response.json()
            assert data["error"] == "rate_limit_exceeded"
            assert "rate_limit" in data

    async def test_429_response_includes_tier(self, client):
        """429 response body should include the tier information."""
        for _ in range(110):
            await client.get("/api/demo")

        response = await client.get("/api/demo")
        if response.status_code == 429:
            data = response.json()
            assert "tier" in data["rate_limit"]

    async def test_remaining_decreases_per_request(self, client):
        """X-RateLimit-Remaining should decrease with each request."""
        resp1 = await client.get("/api/demo")
        resp2 = await client.get("/api/demo")

        if resp1.status_code == 200 and resp2.status_code == 200:
            remaining1 = int(resp1.headers["x-ratelimit-remaining"])
            remaining2 = int(resp2.headers["x-ratelimit-remaining"])
            assert remaining2 < remaining1, "Remaining should decrease"

    async def test_tier_header_present(self, client):
        """Response should include X-RateLimit-Tier header."""
        response = await client.get("/api/demo")
        if response.status_code == 200:
            assert "x-ratelimit-tier" in response.headers


class TestDemoEndpoints:
    """Tests for demo API endpoints."""

    async def test_demo_returns_200(self, client):
        """Demo endpoint should return 200 for first request."""
        response = await client.get("/api/demo")
        assert response.status_code == 200

    async def test_demo_response_structure(self, client):
        """Demo response should have the required fields."""
        response = await client.get("/api/demo")
        if response.status_code == 200:
            data = response.json()
            assert "message" in data
            assert "request_id" in data
            assert "rate_limit" in data

    async def test_info_endpoint(self, client):
        """Info endpoint should return service configuration."""
        response = await client.get("/api/info")
        assert response.status_code == 200
        data = response.json()
        assert "status" in data
        assert "message" in data


class TestApiKeyManagement:
    """Tests for API key CRUD operations."""

    ADMIN_KEY = "admin-secret-key-change-me"

    async def test_create_api_key(self, client):
        """Creating an API key should return the key and metadata."""
        response = await client.post(
            "/api/keys",
            json={"name": "Test Key", "tier": "free"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "Test Key"
        assert data["tier"] == "free"
        assert data["active"] is True
        assert data["key"].startswith("sk_live_")

    async def test_create_api_key_requires_admin(self, client):
        """Creating an API key without admin key should return 403."""
        response = await client.post(
            "/api/keys",
            json={"name": "Test Key"},
            headers={"X-Admin-Key": "wrong-key"},
        )
        assert response.status_code == 403

    async def test_create_premium_key(self, client):
        """Creating a premium-tier key should work."""
        response = await client.post(
            "/api/keys",
            json={"name": "Premium Key", "tier": "premium"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        assert response.status_code == 201
        assert response.json()["tier"] == "premium"

    async def test_create_invalid_tier(self, client):
        """Creating a key with invalid tier should return 400."""
        response = await client.post(
            "/api/keys",
            json={"name": "Bad Key", "tier": "enterprise"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        assert response.status_code == 400

    async def test_list_api_keys(self, client):
        """Listing API keys should return all created keys."""
        # Create a key first
        await client.post(
            "/api/keys",
            json={"name": "List Test"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        response = await client.get(
            "/api/keys",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] >= 1

    async def test_revoke_api_key(self, client):
        """Revoking an API key should make it inactive."""
        # Create a key
        create_resp = await client.post(
            "/api/keys",
            json={"name": "Revoke Test"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        key = create_resp.json()["key"]

        # Revoke it
        revoke_resp = await client.delete(
            f"/api/keys/{key}",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        assert revoke_resp.status_code == 200

        # Verify it's now invalid
        verify_resp = await client.get(
            "/api/keys/verify",
            headers={"X-Api-Key": key},
        )
        assert verify_resp.json()["valid"] is False

    async def test_verify_valid_key(self, client):
        """Verifying a valid key should return valid=true."""
        # Create a key
        create_resp = await client.post(
            "/api/keys",
            json={"name": "Verify Test"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        key = create_resp.json()["key"]

        # Verify it
        verify_resp = await client.get(
            "/api/keys/verify",
            headers={"X-Api-Key": key},
        )
        data = verify_resp.json()
        assert data["valid"] is True
        assert data["tier"] == "free"

    async def test_verify_invalid_key(self, client):
        """Verifying an invalid key should return valid=false."""
        verify_resp = await client.get(
            "/api/keys/verify",
            headers={"X-Api-Key": "sk_live_nonexistent"},
        )
        assert verify_resp.json()["valid"] is False


class TestApiKeyRateLimiting:
    """Tests for API-key-based rate limiting with tiers."""

    ADMIN_KEY = "admin-secret-key-change-me"

    async def test_invalid_api_key_returns_401(self, client):
        """Requests with invalid API key should get 401, not rate limited."""
        response = await client.get(
            "/api/demo",
            headers={"X-Api-Key": "sk_live_invalid_key_12345678"},
        )
        assert response.status_code == 401
        assert response.json()["error"] == "invalid_api_key"

    async def test_valid_api_key_passes(self, client):
        """Requests with valid API key should succeed."""
        # Create a key
        create_resp = await client.post(
            "/api/keys",
            json={"name": "Rate Test"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        key = create_resp.json()["key"]

        # Use it
        response = await client.get(
            "/api/demo",
            headers={"X-Api-Key": key},
        )
        assert response.status_code == 200

    async def test_revoked_key_returns_401(self, client):
        """Requests with revoked API key should get 401."""
        # Create and revoke a key
        create_resp = await client.post(
            "/api/keys",
            json={"name": "Revoke Rate Test"},
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        key = create_resp.json()["key"]

        await client.delete(
            f"/api/keys/{key}",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )

        # Try to use it
        response = await client.get(
            "/api/demo",
            headers={"X-Api-Key": key},
        )
        assert response.status_code == 401


class TestMetricsEndpoint:
    """Tests for the Prometheus metrics endpoint."""

    async def test_metrics_returns_200(self, client):
        """Metrics endpoint should return Prometheus-format data."""
        response = await client.get("/metrics")
        assert response.status_code == 200

    async def test_metrics_not_rate_limited(self, client):
        """Metrics endpoint should never be rate limited."""
        for _ in range(50):
            response = await client.get("/metrics")
            assert response.status_code == 200

    async def test_metrics_contains_counters(self, client):
        """Metrics should contain rate limit counter definitions."""
        # Make a request to generate some metrics
        await client.get("/api/demo")

        response = await client.get("/metrics")
        content = response.text
        assert "rate_limit_requests_total" in content


class TestDecisionEngineEndpoint:
    """Tests for the /api/check standalone decision engine endpoint."""

    ADMIN_KEY = "admin-secret-key-change-me"

    async def test_check_allowed(self, client):
        """A normal check request should return 200 with allowed=True."""
        response = await client.post(
            "/api/check",
            json={"client_id": "test_user_1", "tier": "premium"},
            headers={"X-Internal-Key": self.ADMIN_KEY},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is True
        assert "rate_limit" in data
        assert data["rate_limit"]["limit"] == 1000  # premium default

    async def test_check_requires_internal_key(self, client):
        """Calling check without the internal key should return 403."""
        # Missing key
        response1 = await client.post(
            "/api/check",
            json={"client_id": "test_user_1"},
        )
        assert response1.status_code == 403
        
        # Wrong key
        response2 = await client.post(
            "/api/check",
            json={"client_id": "test_user_1"},
            headers={"X-Internal-Key": "wrong-key"},
        )
        assert response2.status_code == 403

    async def test_check_rate_limit_exceeded(self, client):
        """When a client exceeds the limit, check should return 429 with allowed=False."""
        # The default free tier limit is 100 in testing config
        # Fire 100 requests for the same client_id
        for _ in range(100):
            resp = await client.post(
                "/api/check",
                json={"client_id": "spam_user_engine", "tier": "free"},
                headers={"X-Internal-Key": self.ADMIN_KEY},
            )
            assert resp.status_code == 200

        # The 101st request should be rejected
        resp = await client.post(
            "/api/check",
            json={"client_id": "spam_user_engine", "tier": "free"},
            headers={"X-Internal-Key": self.ADMIN_KEY},
        )
        assert resp.status_code == 429
        data = resp.json()
        assert data["allowed"] is False
        assert "retry-after" in resp.headers
