"""Helpers for tests of the outbox publisher."""

import uuid
from datetime import timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.postgres import create_session_factory
from app.models import OutboxEvent
from app.repositories.redis_streams import DispatchStreamRepository
from app.services.outbox_publisher import OutboxPublisherService
from tests.integration.factories import make_ready_order


# Names the stream that belongs to a test.
def stream_key(settings: Settings) -> str:
    """Return the complete key of the dispatch stream.

    Args:
        settings: Settings of the test.
    """
    return f"{settings.redis_key_prefix}:{settings.dispatch_stream_name}"


# Saves events that are ready to be published.
async def add_events(
    engine: AsyncEngine, count: int = 1, **overrides: Any
) -> list[uuid.UUID]:
    """Create READY orders with one event each.

    Args:
        engine: Engine connected to the test database.
        count: How many events to create.
        **overrides: Column values that replace the defaults.

    Returns:
        The event IDs, the oldest event first.
    """
    event_ids = []
    async with AsyncSession(engine, expire_on_commit=False) as session:
        orders = [make_ready_order() for _ in range(count)]
        session.add_all(orders)
        await session.flush()
        for age, order in zip(range(count, 0, -1), orders, strict=True):
            values = {
                "order_id": order.id,
                "event_type": "ORDER_READY_FOR_DISPATCH",
                "payload": {
                    "order_id": str(order.id),
                    "restaurant_id": str(order.restaurant_id),
                },
                "available_at": func.now() - timedelta(seconds=age),
            }
            event = OutboxEvent(id=uuid.uuid4(), **(values | overrides))
            session.add(event)
            event_ids.append(event.id)
        await session.commit()
    return event_ids


# Reads one event as other transactions see it.
async def load_event(engine: AsyncEngine, event_id: uuid.UUID) -> OutboxEvent:
    """Return the committed state of an event.

    Args:
        engine: Engine connected to the test database.
        event_id: Event to load.
    """
    async with AsyncSession(engine) as session:
        return await session.get_one(OutboxEvent, event_id)


# Reads how far away the next possible claim is.
async def seconds_until_available(engine: AsyncEngine, event_id: uuid.UUID) -> float:
    """Return the time until an event can be claimed, by the database clock.

    Args:
        engine: Engine connected to the test database.
        event_id: Event to look at.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(
                func.extract("epoch", OutboxEvent.available_at - func.now())
            ).where(OutboxEvent.id == event_id)
        )


# Lets time pass without waiting.
async def make_available(engine: AsyncEngine, *event_ids: uuid.UUID) -> None:
    """Let claims expire or retry times arrive.

    Args:
        engine: Engine connected to the test database.
        *event_ids: Events to change.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id.in_(event_ids))
            .values(available_at=func.now() - timedelta(seconds=1))
        )


# Reads the messages that reached Redis.
async def read_stream(redis: Redis, settings: Settings) -> list[tuple[str, dict]]:
    """Return entry IDs and fields, oldest first.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
    """
    return await redis.xrange(stream_key(settings))


# Reads which events reached Redis.
async def read_event_ids(redis: Redis, settings: Settings) -> list[uuid.UUID]:
    """Return the event ID of every message, oldest first.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
    """
    return [
        uuid.UUID(fields["event_id"])
        for _, fields in await read_stream(redis, settings)
    ]


# Builds a publisher that a test controls pass by pass.
def make_publisher(
    engine: AsyncEngine, redis: Redis, settings: Settings, name: str = "test"
) -> OutboxPublisherService:
    """Return a publisher service.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the messages.
        settings: Settings of the test.
        name: Name of the publisher in the logs.
    """
    return OutboxPublisherService(
        create_session_factory(engine),
        DispatchStreamRepository(
            redis, settings.redis_key_prefix, settings.dispatch_stream_name
        ),
        settings,
        name,
    )
