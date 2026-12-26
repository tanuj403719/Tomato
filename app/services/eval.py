"""Creation of test actors for evaluation."""

import logging
import math
import random
import time

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Actor, ActorRole, create_access_token
from app.models import Customer, Restaurant, Rider
from app.repositories.actors import ActorRepository
from app.schemas.common import Location
from app.schemas.eval import (
    ActorCredentials,
    CreateActorsRequest,
    CreateActorsResponse,
    RiderCredentials,
)

logger = logging.getLogger(__name__)

# Our choice: a realistic distance for food delivery within one city.
RESTAURANT_RADIUS_KM = 3
_KM_PER_DEGREE = 111.32


# Picks a pickup point for a restaurant.
def random_location_near(center: Location, radius_km: float) -> Location:
    """Return a random point within a distance of another point.

    Args:
        center: Middle of the area.
        radius_km: Largest distance from the middle.

    Returns:
        A point inside the circle.
    """
    # Without the square root, points would crowd around the middle, because
    # an outer ring has more area than an inner ring of the same width.
    distance = radius_km * math.sqrt(random.random())
    angle = random.uniform(0, 2 * math.pi)

    latitude = center.lat + distance * math.cos(angle) / _KM_PER_DEGREE
    # Lines of longitude move closer together away from the equator, so the
    # same distance covers more degrees.
    km_per_degree = _KM_PER_DEGREE * math.cos(math.radians(center.lat))
    longitude = center.lng + distance * math.sin(angle) / km_per_degree

    # Stay valid at the poles, and continue at -180 after passing 180.
    return Location(
        lat=max(-90.0, min(90.0, latitude)), lng=(longitude + 180) % 360 - 180
    )


# Creates batches of actors with their tokens.
class EvalService:
    """Prepares the actors an evaluator needs to use the API."""

    # Stores what is needed to create actors and tokens.
    def __init__(
        self,
        session: AsyncSession,
        repository: ActorRepository,
        jwt_secret: SecretStr,
        token_lifetime_seconds: int,
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control the transaction.
            repository: Actor queries that use the same session.
            jwt_secret: Token signing secret.
            token_lifetime_seconds: How long new tokens stay valid.
        """
        self._session = session
        self._repository = repository
        self._jwt_secret = jwt_secret
        self._token_lifetime_seconds = token_lifetime_seconds

    # Creates one batch: every requested actor or none.
    async def create_actors(self, request: CreateActorsRequest) -> CreateActorsResponse:
        """Create actors in a single transaction.

        Riders start OFFLINE and without a location. Both belong to the later
        location feature.

        Args:
            request: Validated counts, area and rider capacity.

        Returns:
            The ID and token of each actor.
        """
        riders = [
            Rider(name=f"Eval Rider {number}", capacity=request.rider_capacity)
            for number in range(1, request.riders + 1)
        ]
        restaurants = []
        for number in range(1, request.restaurants + 1):
            location = random_location_near(request.near, RESTAURANT_RADIUS_KM)
            restaurants.append(
                Restaurant(
                    name=f"Eval Restaurant {number}",
                    address=f"Eval Street {number}",
                    latitude=location.lat,
                    longitude=location.lng,
                )
            )
        customers = [
            Customer(name=f"Eval Customer {number}")
            for number in range(1, request.customers + 1)
        ]

        async with self._session.begin():
            await self._repository.add_actors([*riders, *restaurants, *customers])
            # Still inside the transaction: if a token cannot be created, no
            # actor is saved either.
            response = CreateActorsResponse(
                riders=[
                    RiderCredentials(
                        id=rider.id,
                        token=self._create_token(rider, ActorRole.RIDER),
                        capacity=rider.capacity,
                    )
                    for rider in riders
                ],
                restaurants=[
                    ActorCredentials(
                        id=restaurant.id,
                        token=self._create_token(restaurant, ActorRole.RESTAURANT),
                    )
                    for restaurant in restaurants
                ],
                customers=[
                    ActorCredentials(
                        id=customer.id,
                        token=self._create_token(customer, ActorRole.CUSTOMER),
                    )
                    for customer in customers
                ],
            )

        logger.info(
            "Evaluator actors created",
            extra={
                "riders": len(riders),
                "restaurants": len(restaurants),
                "customers": len(customers),
            },
        )
        return response

    # Issues the token of one saved actor.
    def _create_token(self, row: Customer | Restaurant | Rider, role: ActorRole) -> str:
        """Create a token for a database row.

        Args:
            row: Saved actor.
            role: Role that belongs to its table.

        Returns:
            A signed token.
        """
        return create_access_token(
            Actor(id=row.id, role=role),
            self._jwt_secret,
            self._token_lifetime_seconds,
            current_time=time.time(),
        )
