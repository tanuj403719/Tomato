"""Request and response formats of the evaluator API."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import Location

# strict=True refuses 2.5, "10" and true. The limit stops a typing mistake from
# filling the database.
ActorCount = Annotated[int, Field(strict=True, ge=0, le=10_000)]


# Describes how many actors to create, and where.
class CreateActorsRequest(BaseModel):
    """Request for a batch of test actors."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "riders": 10,
                "restaurants": 5,
                "customers": 20,
                "near": {"lat": 28.61, "lng": 77.03},
                "rider_capacity": 2,
            }
        }
    )

    riders: ActorCount
    restaurants: ActorCount
    customers: ActorCount
    near: Location = Field(description="Restaurants are placed around this point")
    rider_capacity: int = Field(
        default=3,
        strict=True,
        ge=1,
        le=3,
        description="Most active orders each rider can carry at once",
    )


# Describes a created customer or restaurant.
class ActorCredentials(BaseModel):
    """An actor's ID and the token that proves its identity."""

    id: uuid.UUID
    token: str


# Describes a created rider.
class RiderCredentials(ActorCredentials):
    """A rider's ID, token and capacity."""

    capacity: int


# Describes every actor of a batch.
class CreateActorsResponse(BaseModel):
    """The created actors, grouped by role."""

    riders: list[RiderCredentials]
    restaurants: list[ActorCredentials]
    customers: list[ActorCredentials]
