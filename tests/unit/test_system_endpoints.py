"""Tests of the root, health and documentation endpoints using fake checks."""

import logging
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.config import Settings
from app.dependencies.health import get_health_service
from app.main import create_app
from app.services.health import HealthCheck, HealthService
from tests.helpers import open_client

SECRET_ERROR_TEXT = "cannot connect with password fake-secret"


# Fake check for a dependency that works.
async def passing_check() -> None:
    """Finish without an error, as a check of a working dependency does."""


# Fake check for a dependency that is down.
async def failing_check() -> None:
    """Fail the way a check of an unavailable dependency does.

    Raises:
        ConnectionError: Always, with text that must never reach a client.
    """
    raise ConnectionError(SECRET_ERROR_TEXT)


# Creates an application that has not connected to anything.
@pytest.fixture
def app(unreachable_settings: Settings) -> FastAPI:
    """Return an application whose startup code has not run.

    Args:
        unreachable_settings: Settings pointing at no real database.

    Returns:
        The application under test.
    """
    return create_app(unreachable_settings)


# Creates an HTTP client for the application.
@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Yield a client that calls the application in memory.

    Args:
        app: The application under test.

    Yields:
        The HTTP client.
    """
    async with open_client(app) as http_client:
        yield http_client


# Replaces the real health service with one that uses fake checks.
def use_fake_checks(
    app: FastAPI, postgres_check: HealthCheck, redis_check: HealthCheck
) -> None:
    """Override the health service dependency.

    Args:
        app: The application to modify.
        postgres_check: Fake PostgreSQL check.
        redis_check: Fake Redis check.
    """
    service = HealthService(postgres_check, redis_check, timeout_seconds=1)
    app.dependency_overrides[get_health_service] = lambda: service


# Checks the welcome endpoint.
async def test_root_returns_welcome_message(client: AsyncClient) -> None:
    """GET / returns HTTP 200 and exactly the documented message."""
    response = await client.get("/")

    assert response.status_code == 200
    assert response.json() == {"message": "Welcome to Tomato Live API"}


# Checks readiness when everything works.
async def test_health_returns_200_when_dependencies_are_up(
    app: FastAPI, client: AsyncClient
) -> None:
    """GET /health returns HTTP 200 when both dependencies work."""
    use_fake_checks(app, passing_check, passing_check)

    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "dependencies": {"postgres": "up", "redis": "up"},
    }


# Checks readiness for every combination of failures.
@pytest.mark.parametrize(
    ("postgres_check", "redis_check", "expected_dependencies"),
    [
        pytest.param(
            failing_check,
            passing_check,
            {"postgres": "down", "redis": "up"},
            id="postgres-down",
        ),
        pytest.param(
            passing_check,
            failing_check,
            {"postgres": "up", "redis": "down"},
            id="redis-down",
        ),
        pytest.param(
            failing_check,
            failing_check,
            {"postgres": "down", "redis": "down"},
            id="both-down",
        ),
    ],
)
async def test_health_returns_503_when_a_dependency_is_down(
    app: FastAPI,
    client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
    postgres_check: HealthCheck,
    redis_check: HealthCheck,
    expected_dependencies: dict[str, str],
) -> None:
    """GET /health returns HTTP 503, names the failure and hides its details."""
    use_fake_checks(app, postgres_check, redis_check)

    with caplog.at_level(logging.DEBUG):
        response = await client.get("/health")

    assert response.status_code == 503
    # Comparing the whole body also proves that no error text was added.
    assert response.json() == {
        "status": "unhealthy",
        "dependencies": expected_dependencies,
    }
    # The failure must be logged, but without the raw error message.
    failures = [r for r in caplog.records if r.name == "app.services.health"]
    assert len(failures) == list(expected_dependencies.values()).count("down")
    assert all("fake-secret" not in str(vars(record)) for record in failures)


# Checks that liveness ignores failing dependencies.
async def test_liveness_ignores_dependencies(app: FastAPI, client: AsyncClient) -> None:
    """GET /health/live returns HTTP 200 even when both dependencies are down."""
    use_fake_checks(app, failing_check, failing_check)

    response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


# Checks that the interactive documentation is served.
async def test_swagger_documentation_is_accessible(client: AsyncClient) -> None:
    """GET /docs serves Swagger UI and the schema lists our endpoints."""
    docs = await client.get("/docs")
    schema = await client.get("/openapi.json")

    assert docs.status_code == 200
    assert "swagger-ui" in docs.text
    assert {"/", "/health", "/health/live"} <= schema.json()["paths"].keys()
