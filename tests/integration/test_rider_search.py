"""Tests of the search for nearby riders and of the cleanup."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.dependencies.riders import create_rider_location_service
from app.models import Order, Rider
from app.models.enums import DispatchStatus, OrderStatus, RiderAvailability
from app.services import rider_locations
from app.services.rider_locations import NearbyRider, RiderLocationService
from tests.integration.factories import cancelled_and_refunded, make_assigned_order
from tests.integration.rider_locations import (
    RESTAURANT_LATITUDE,
    RESTAURANT_LONGITUDE,
    add_orders,
    add_riders,
    age_rider,
    make_repository,
    place_rider,
    stored_riders,
)

pytestmark = pytest.mark.integration


# Provides the service with real databases.
@pytest.fixture
async def service(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> AsyncIterator[RiderLocationService]:
    """Yield a location service that uses the keys of the current test.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the current test.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield create_rider_location_service(settings, session, redis)


# Searches around the restaurant used by all tests.
async def search(service: RiderLocationService, **options: Any) -> list[NearbyRider]:
    """Run a search from the restaurant.

    Args:
        service: Service under test.
        **options: ``radius_km`` or ``limit``.
    """
    return await service.find_nearby_riders(
        RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE, **options
    )


# --- Distance ---


# Checks sequence and content of the results.
async def test_nearest_rider_comes_first(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """Riders are sorted by distance, whatever sequence they arrived in."""
    far, near, middle = await add_riders(engine, redis, settings, [2.5, 0.5, 1.5])

    riders = await search(service)

    assert [rider.rider_id for rider in riders] == [near, middle, far]
    assert [rider.distance_km for rider in riders] == pytest.approx(
        [0.5, 1.5, 2.5], abs=0.01
    )
    assert riders[0].longitude == pytest.approx(RESTAURANT_LONGITUDE, abs=1e-5)
    assert riders[0].latitude > RESTAURANT_LATITUDE


# Checks the search area.
async def test_riders_outside_the_radius_are_excluded(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """The default is 3 km, and a search can ask for another radius."""
    inside, outside = await add_riders(engine, redis, settings, [2.9, 3.1])

    assert [r.rider_id for r in await search(service)] == [inside]
    wider = await search(service, radius_km=4)
    assert [r.rider_id for r in wider] == [inside, outside]


# Checks the number of results.
async def test_limit_keeps_the_nearest_riders(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """With a limit of two, the third rider is left out."""
    ids = await add_riders(engine, redis, settings, [0.1, 0.2, 0.3])

    assert [r.rider_id for r in await search(service, limit=2)] == ids[:2]


# Checks searches that cannot find anyone.
async def test_search_without_riders_is_empty(service: RiderLocationService) -> None:
    """No riders, or a point beyond the map of Redis, is not an error."""
    assert await search(service) == []
    assert await service.find_nearby_riders(89, 0) == []


# --- Who is suitable ---


# Checks that riders who disappeared are not suggested.
async def test_stale_riders_are_excluded_and_can_return(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """Riders are ignored after 60 seconds, even before any cleanup."""
    stale, fresh = await add_riders(engine, redis, settings, [0.1, 0.2])
    await age_rider(redis, settings, stale, 61)
    await age_rider(redis, settings, fresh, 55)

    assert [r.rider_id for r in await search(service)] == [fresh]
    assert stale in (await stored_riders(redis, settings))[0]

    await place_rider(redis, settings, stale, 0.1)
    assert [r.rider_id for r in await search(service)] == [stale, fresh]


# Checks incomplete data.
async def test_incomplete_riders_are_excluded(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """Riders unknown to PostgreSQL or without an update time are ignored."""
    complete, without_time = await add_riders(engine, redis, settings, [0.3, 0.2])
    await place_rider(redis, settings, uuid.uuid4(), 0.1)
    await redis.zrem(f"{settings.redis_key_prefix}:riders:last_seen", str(without_time))

    assert [r.rider_id for r in await search(service)] == [complete]


# Checks the effect of capacity.
@pytest.mark.parametrize(
    ("capacity", "active_orders", "free_capacity"),
    [(1, 0, 1), (1, 1, None), (2, 1, 1), (3, 0, 3), (3, 2, 1), (3, 3, None)],
)
async def test_only_riders_with_free_capacity_are_included(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    capacity: int,
    active_orders: int,
    free_capacity: int | None,
) -> None:
    """A rider is suitable while active orders are fewer than the capacity."""
    [rider_id] = await add_riders(engine, redis, settings, [1], capacity=capacity)
    await add_orders(engine, rider_id, active_orders)

    riders = await search(service)

    expected = [] if free_capacity is None else [free_capacity]
    assert [rider.free_capacity for rider in riders] == expected


# Checks which orders use capacity.
async def test_only_active_orders_use_capacity(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """Picked up orders count; delivered and cancelled ones do not."""
    [rider_id] = await add_riders(engine, redis, settings, [1], capacity=2)
    for values in (
        {
            "current_status": OrderStatus.DELIVERED,
            "dispatch_status": DispatchStatus.COMPLETED,
        },
        {**cancelled_and_refunded(), "dispatch_status": DispatchStatus.CANCELLED},
    ):
        await add_orders(engine, rider_id, 3, **values)
    await add_orders(engine, rider_id, 1, current_status=OrderStatus.PICKED_UP)

    assert [rider.free_capacity for rider in await search(service)] == [1]


# Checks the meaning of the status stored in PostgreSQL.
@pytest.mark.parametrize(
    ("status", "is_included"),
    [
        (RiderAvailability.OFFLINE, True),
        (RiderAvailability.AVAILABLE, True),
        (RiderAvailability.BUSY, False),
    ],
)
async def test_redis_decides_who_is_online(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    status: RiderAvailability,
    is_included: bool,
) -> None:
    """OFFLINE in PostgreSQL is only a default; BUSY is a deliberate pause."""
    await add_riders(engine, redis, settings, [1], availability_status=status)

    assert bool(await search(service)) is is_included


# --- Widening ---


# Checks that unsuitable riders cannot hide a suitable one.
async def test_search_looks_beyond_unsuitable_riders(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """The 46th rider is found, with a few queries instead of one per rider."""
    distances = [0.02 * number for number in range(1, 47)]
    ids = await add_riders(engine, redis, settings, distances, capacity=1)
    for rider_id in ids[:20]:
        await age_rider(redis, settings, rider_id, 61)
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                make_assigned_order(rider=await session.get_one(Rider, rider_id))
                for rider_id in ids[20:45]
            ]
        )
        await session.commit()
    statements: list[str] = []

    # Records each statement that is sent to PostgreSQL.
    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        """Remember a statement.

        Args:
            _conn: Ignored.
            _cursor: Ignored.
            statement: SQL text.
            *_: Ignored.
        """
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)

    riders = await search(service, limit=1)

    assert [rider.rider_id for rider in riders] == [ids[45]]
    # The rounds examine 4, 16, 64 riders. The first two find only stale and
    # full ones, or no online rider at all.
    assert 1 <= len(statements) <= 3
    # Written into the SQL, so that the index of active orders can be used.
    assert "IN ('READY', 'PICKED_UP')" in statements[0]


# Checks that a search cannot go on without end.
async def test_search_stops_at_the_configured_limit(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With a limit of five, the sixth rider is not found, and this is logged."""
    *nearest, _suitable = await add_riders(
        engine, redis, settings, [0.1 * number for number in range(1, 7)]
    )
    for rider_id in nearest:
        await age_rider(redis, settings, rider_id, 61)
    limited = settings.model_copy(update={"rider_search_max_candidates": 5})

    async with AsyncSession(engine) as session:
        service = create_rider_location_service(limited, session, redis)
        assert await search(service, limit=1) == []

    assert "Rider search stopped at its limit" in caplog.text


# --- Cleanup ---


# Checks which riders are removed.
async def test_cleanup_removes_only_stale_riders(
    service: RiderLocationService,
    redis: Redis,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Five stale riders disappear in batches of two; the fresh one stays."""
    monkeypatch.setattr(rider_locations, "CLEANUP_BATCH_SIZE", 2)
    fresh, *stale = [uuid.uuid4() for _ in range(6)]
    for rider_id in (fresh, *stale):
        await place_rider(redis, settings, rider_id, 1)
    for rider_id in stale:
        await age_rider(redis, settings, rider_id, 61)

    assert await service.remove_stale_riders() == 5

    assert await stored_riders(redis, settings) == ({fresh}, {fresh})
    assert await service.remove_stale_riders() == 0


# Checks that one batch is limited.
async def test_cleanup_batch_is_bounded(redis: Redis, settings: Settings) -> None:
    """A batch removes no more riders than requested, oldest first."""
    ids = [uuid.uuid4() for _ in range(3)]
    for number, rider_id in enumerate(ids):
        await place_rider(redis, settings, rider_id, 1)
        await age_rider(redis, settings, rider_id, 100 - number)

    assert await make_repository(redis, settings).remove_stale(2) == 2

    assert await stored_riders(redis, settings) == ({ids[2]}, {ids[2]})


# Checks the race between a returning rider and the cleanup.
async def test_cleanup_never_removes_a_returning_rider(
    service: RiderLocationService, redis: Redis, settings: Settings
) -> None:
    """Whoever sends an update during a cleanup is online afterwards."""
    ids = [uuid.uuid4() for _ in range(20)]
    everyone = set(ids)

    # Repeated, because each round interleaves the commands differently.
    for _ in range(25):
        for rider_id in ids:
            await place_rider(redis, settings, rider_id, 1)
            await age_rider(redis, settings, rider_id, 61)

        await asyncio.gather(
            service.remove_stale_riders(),
            *(place_rider(redis, settings, rider_id, 1) for rider_id in ids),
            service.remove_stale_riders(),
        )

        assert await stored_riders(redis, settings) == (everyone, everyone)


# Checks that a search changes nothing.
async def test_search_assigns_nothing(
    service: RiderLocationService,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
) -> None:
    """Finding a rider is only a suggestion: the order keeps no rider."""
    [rider_id] = await add_riders(engine, redis, settings, [1], capacity=1)

    first, second = await search(service), await search(service)

    assert [r.rider_id for r in first] == [r.rider_id for r in second] == [rider_id]
    async with AsyncSession(engine) as session:
        query = Order.__table__.select().where(Order.rider_id == rider_id)
        assert (await session.execute(query)).first() is None
