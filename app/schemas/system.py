"""Response schemas for the root and health endpoints."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


# Lists the possible states of a dependency such as PostgreSQL.
class DependencyStatus(StrEnum):
    """State of one infrastructure dependency."""

    UP = "up"
    DOWN = "down"


# Describes the response of GET /.
class RootResponse(BaseModel):
    """Welcome message."""

    message: str


# Groups the state of each dependency the application needs.
class DependencyStatuses(BaseModel):
    """State of every required dependency."""

    postgres: DependencyStatus
    redis: DependencyStatus


# Describes the response of GET /health.
class HealthResponse(BaseModel):
    """Readiness result with one status per dependency."""

    status: Literal["healthy", "unhealthy"]
    dependencies: DependencyStatuses


# Describes the response of GET /health/live.
class LivenessResponse(BaseModel):
    """Liveness result."""

    status: Literal["alive"] = "alive"
