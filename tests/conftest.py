"""
Shared test fixtures and configuration.

WHY conftest.py?
    pytest automatically discovers and loads conftest.py files.
    Fixtures defined here are available to ALL test files without importing.
    This is the standard place for:
    - Shared fixtures (fake Redis, test client, etc.)
    - Test configuration
    - Monkeypatching defaults

WHY fakeredis?
    - Unit tests must NOT depend on a running Redis instance
    - fakeredis is a pure Python in-memory implementation of Redis
    - It supports the same commands (INCR, EXPIRE, HSET, Lua scripts, etc.)
    - Tests run fast (no network I/O) and are deterministic (no shared state)
"""

import pytest
import fakeredis.aioredis

from httpx import ASGITransport, AsyncClient


@pytest.fixture
async def fake_redis():
    """
    Provide a fresh fakeredis instance for each test.

    WHY a new instance per test?
    - Test isolation: each test starts with a clean Redis (no leftover keys)
    - No flaky tests due to shared state between test functions
    - The fixture is async because our Redis client is async
    """
    server = fakeredis.FakeServer()
    client = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    yield client
    await client.aclose()


@pytest.fixture
async def test_app(fake_redis):
    """
    Create a FastAPI test application with fakeredis injected.

    WHY monkeypatch the dependencies module?
    - We replace the real Redis client with fakeredis
    - The app thinks it's talking to real Redis, but it's all in-memory
    - No Docker/Redis needed to run tests

    HOW the override works:
    - We import the dependencies module and overwrite its module-level variables
    - When the rate limiter middleware calls get_rate_limiter(), it gets
      an instance backed by fakeredis
    """
    from app import dependencies
    from app.algorithms.sliding_window import SlidingWindowLimiter
    from app.config import get_settings

    settings = get_settings()

    # Override the module-level Redis client
    dependencies._redis_client = fake_redis
    # Create a rate limiter using the fake Redis
    dependencies._rate_limiter = SlidingWindowLimiter(fake_redis)

    # Import app AFTER setting up dependencies
    from app.main import app

    yield app

    # Cleanup
    dependencies._redis_client = None
    dependencies._rate_limiter = None


@pytest.fixture
async def client(test_app):
    """
    Async HTTP test client for FastAPI.

    WHY httpx.AsyncClient instead of TestClient?
    - TestClient is synchronous and doesn't work well with async middleware
    - AsyncClient with ASGITransport calls the app directly (no real HTTP server)
    - Faster than real HTTP, but tests the full request/response cycle
    """
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
