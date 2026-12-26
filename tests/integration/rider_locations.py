"""Helpers for tests that use rider locations."""

import uuid
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import Rider
from app.repositories.rider_locations import RiderLocationRepository
from tests.integration.factories import make_assigned_order, make_rider

RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE = 28.61, 77.03
# Length of one degree of latitude on the globe that Redis uses.
KM_PER_DEGREE = 111.226


# Gives tests the same view of Redis as the application.
def make_repository(redis: Redis, settings: Settings) -> RiderLocationRepository:
    """Return a repository that uses the keys of the current test.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
    """
    return RiderLocationRepository(
        redis, settings.redis_key_prefix, settings.rider_inactivity_timeout_seconds
    )


# Puts a rider somewhere without using the API.
async def place_rider(
    redis: Redis, settings: Settings, rider_id: uuid.UUID, distance_km: float
) -> None:
    """Store a fresh position north of the restaurant.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
        rider_id: Rider to place.
        distance_km: Distance from the restaurant.
    """
    await make_repository(redis, settings).save(
        rider_id,
        RESTAURANT_LATITUDE + distance_km / KM_PER_DEGREE,
        RESTAURANT_LONGITUDE,
        add_unknown=True,
    )


# Simulates that time has passed since a rider's last update.
async def age_rider(
    redis: Redis, settings: Settings, rider_id: uuid.UUID, seconds: float
) -> None:
    """Move a rider's last update into the past, instead of waiting.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
        rider_id: Rider whose last update changes.
        seconds: How much older it becomes.
    """
    key = f"{settings.redis_key_prefix}:riders:last_seen"
    await redis.zincrby(key, -seconds * 1000, str(rider_id))


# Lists who is stored in Redis.
async def stored_riders(
    redis: Redis, settings: Settings
) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """Return the riders in the geospatial and in the freshness index.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
    """
    prefix = settings.redis_key_prefix
    geo, last_seen = [
        {uuid.UUID(member) for member in await redis.zrange(key, 0, -1)}
        for key in (f"{prefix}:riders:geo", f"{prefix}:riders:last_seen")
    ]
    return geo, last_seen


# Saves riders in PostgreSQL and places them in Redis.
async def add_riders(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    distances_km: list[float],
    **overrides: Any,
) -> list[uuid.UUID]:
    """Create one fresh rider per distance.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the current test.
        distances_km: Distances from the restaurant.
        **overrides: Rider values that replace the defaults.

    Returns:
        The rider IDs in the same sequence as the distances.
    """
    riders = [make_rider(**overrides) for _ in distances_km]
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all(riders)
        await session.commit()
    for rider, distance_km in zip(riders, distances_km, strict=True):
        await place_rider(redis, settings, rider.id, distance_km)
    return [rider.id for rider in riders]


# Gives a rider orders.
async def add_orders(
    engine: AsyncEngine, rider_id: uuid.UUID, count: int, **overrides: Any
) -> None:
    """Save orders that are assigned to a rider.

    Args:
        engine: Engine connected to the test database.
        rider_id: Rider who carries them.
        count: How many to create.
        **overrides: Order values that replace the defaults.
    """
    async with AsyncSession(engine) as session:
        rider = await session.get_one(Rider, rider_id)
        session.add_all(
            [make_assigned_order(rider=rider, **overrides) for _ in range(count)]
        )
        await session.commit()
