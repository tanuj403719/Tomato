"""FastAPI dependency that provides the health service."""

from fastapi import Request

from app.services.health import HealthService


# Provides the health service that was created at application startup.
def get_health_service(request: Request) -> HealthService:
    """Return the application's health service.

    Args:
        request: The current request, used to reach the application state.

    Returns:
        The shared ``HealthService`` instance.
    """
    return request.app.state.health_service
