"""Root and health endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.dependencies.health import get_health_service
from app.schemas.system import HealthResponse, LivenessResponse, RootResponse
from app.services.health import HealthService

router = APIRouter(tags=["System"])


# Handles GET /, a simple sign that the API is reachable.
@router.get("/")
async def read_root() -> RootResponse:
    """Return a welcome message."""
    return RootResponse(message="Welcome to Tomato Live API")


# Handles GET /health, the readiness check.
@router.get(
    "/health",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": HealthResponse,
            "description": "At least one dependency is unavailable",
        }
    },
)
async def read_health(
    response: Response,
    health_service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthResponse:
    """Report whether PostgreSQL and Redis are available.

    Returns HTTP 200 when both are available and HTTP 503 otherwise.
    """
    result = await health_service.check_readiness()
    if result.status == "unhealthy":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return result


# Handles GET /health/live, the liveness check.
@router.get("/health/live")
async def read_liveness() -> LivenessResponse:
    """Report that the application itself is running.

    This deliberately does not check PostgreSQL or Redis.
    """
    return LivenessResponse()
