"""Helpers for tests of the dispatch worker."""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.postgres import create_session_factory
from app.dependencies.riders import create_rider_location_service
from app.dependencies.tracking import create_tracking_notifier
from app.models import DispatchJob, Order, OutboxEvent, RejectedMessage, RiderOffer
from app.models.enums import DispatchStatus
from app.repositories.redis_streams import DispatchConsumerRepository
from app.schemas.dispatch import DispatchMessage
from app.services.dispatch import DispatchService
from app.services.dispatch_consumer import DispatchConsumerService
from app.services.rider_locations import NearbyRider, RiderLocationService
from tests.integration.factories import make_ready_order, make_restaurant
from tests.integration.outbox import stream_key
from tests.integration.rider_locations import (
    RESTAURANT_LATITUDE,
    RESTAURANT_LONGITUDE,
)

# --- PostgreSQL ---


# Saves an order whose event was published.
async def add_ready_order(engine: AsyncEngine, **overrides: Any) -> DispatchMessage:
    """Create an order of the restaurant that all rider positions refer to.

    The customer lives about 19 km away from the restaurant.

    Args:
        engine: Engine connected to the test database.
        **overrides: Order values that replace the defaults.

    Returns:
        The message that the publisher would have sent.
    """
    restaurant = make_restaurant(
        latitude=RESTAURANT_LATITUDE, longitude=RESTAURANT_LONGITUDE
    )
    async with AsyncSession(engine, expire_on_commit=False) as session:
        order = make_ready_order(**({"restaurant": restaurant} | overrides))
        session.add_all([restaurant, order])
        await session.flush()
        event = OutboxEvent(
            id=uuid.uuid4(),
            order_id=order.id,
            event_type="ORDER_READY_FOR_DISPATCH",
            payload={
                "order_id": str(order.id),
                "restaurant_id": str(order.restaurant_id),
            },
            published_at=func.now(),
        )
        session.add(event)
        await session.commit()
        await session.refresh(event)
        return DispatchMessage(
            event_id=event.id,
            event_type=event.event_type,
            order_id=order.id,
            restaurant_id=order.restaurant_id,
            created_at=event.created_at,
        )


# Saves an order whose message was already received.
async def add_job(engine: AsyncEngine, **overrides: Any) -> uuid.UUID:
    """Create a READY order with a dispatch job that is due.

    Args:
        engine: Engine connected to the test database.
        **overrides: Order values that replace the defaults.

    Returns:
        ID of the order.
    """
    values = {"dispatch_status": DispatchStatus.SEARCHING} | overrides
    message = await add_ready_order(engine, **values)
    async with AsyncSession(engine) as session, session.begin():
        session.add(DispatchJob(order_id=message.order_id, event_id=message.event_id))
    return message.order_id


# Reads an order as other transactions see it.
async def load_order(engine: AsyncEngine, order_id: uuid.UUID) -> Order:
    """Return the committed state of an order.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to load.
    """
    async with AsyncSession(engine) as session:
        return await session.get_one(Order, order_id)


# Reads the job of an order.
async def load_job(engine: AsyncEngine, order_id: uuid.UUID) -> DispatchJob | None:
    """Return the committed state of a job, or None if there is none.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose job to load.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(DispatchJob).where(DispatchJob.order_id == order_id)
        )


# Reads the offers of an order.
async def load_offers(engine: AsyncEngine, order_id: uuid.UUID) -> Sequence[RiderOffer]:
    """Return all offers of an order, the oldest round first.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose offers to load.
    """
    async with AsyncSession(engine) as session:
        result = await session.scalars(
            select(RiderOffer)
            .where(RiderOffer.order_id == order_id)
            .order_by(RiderOffer.offered_at)
        )
        return result.all()


# Reads which messages were refused.
async def load_rejections(
    engine: AsyncEngine, settings: Settings
) -> Sequence[RejectedMessage]:
    """Return the rejected messages of the current test.

    Args:
        engine: Engine connected to the test database.
        settings: Settings of the test.
    """
    async with AsyncSession(engine) as session:
        result = await session.scalars(
            select(RejectedMessage)
            .where(RejectedMessage.stream == stream_key(settings))
            .order_by(RejectedMessage.rejected_at)
        )
        return result.all()


# Lets time pass without waiting.
async def pass_time(engine: AsyncEngine, order_id: uuid.UUID, seconds: float) -> None:
    """Move all times of a dispatch into the past.

    For the application, this looks as if the time had passed.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose job and offers become older.
        seconds: How much older they become.
    """
    age = timedelta(seconds=seconds)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.order_id == order_id)
            .values(available_at=DispatchJob.available_at - age)
        )
        await session.execute(
            update(RiderOffer)
            .where(RiderOffer.order_id == order_id)
            .values(
                offered_at=RiderOffer.offered_at - age,
                expires_at=RiderOffer.expires_at - age,
            )
        )


# Changes only the time of the next step.
async def make_due(engine: AsyncEngine, order_id: uuid.UUID) -> None:
    """Let a job be due now, although its offers may still be valid.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose job to change.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.order_id == order_id)
            .values(available_at=func.now() - timedelta(seconds=1))
        )


# Reads how far away the next step is.
async def seconds_until_due(engine: AsyncEngine, order_id: uuid.UUID) -> float:
    """Return the time until a job is due, by the database clock.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose job to look at.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(func.extract("epoch", DispatchJob.available_at - func.now())).where(
                DispatchJob.order_id == order_id
            )
        )


# --- Redis ---


# Puts a message into the stream.
async def send_message(
    redis: Redis, settings: Settings, message: DispatchMessage, **overrides: str | None
) -> str:
    """Append a message as the publisher does.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
        message: Message to send.
        **overrides: Fields that replace the original ones. None removes a field.

    Returns:
        The entry ID.
    """
    fields = message.to_fields() | overrides
    return await redis.xadd(
        stream_key(settings),
        {name: value for name, value in fields.items() if value is not None},
    )


# Reads which messages wait for a confirmation.
async def load_pending(redis: Redis, settings: Settings) -> dict[str, str]:
    """Return the entry IDs of pending messages and who received them.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
    """
    entries = await redis.xpending_range(
        stream_key(settings), settings.dispatch_consumer_group, "-", "+", 1000
    )
    return {entry["message_id"]: entry["consumer"] for entry in entries}


# Lets the idle time pass without waiting.
async def age_pending(redis: Redis, settings: Settings, seconds: float = 60) -> None:
    """Pretend that pending messages were delivered some time ago.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
        seconds: How long ago.
    """
    for entry_id, consumer in (await load_pending(redis, settings)).items():
        await redis.xclaim(
            stream_key(settings),
            settings.dispatch_consumer_group,
            consumer,
            0,
            [entry_id],
            idle=int(seconds * 1000),
            justid=True,
        )


# --- Services ---


# Builds access to the stream for one group member.
def make_stream(
    redis: Redis, settings: Settings, name: str
) -> DispatchConsumerRepository:
    """Return a consumer repository.

    Args:
        redis: Client for the messages.
        settings: Settings of the test.
        name: Name of the consumer.
    """
    return DispatchConsumerRepository(
        redis,
        settings.redis_key_prefix,
        settings.dispatch_stream_name,
        settings.dispatch_consumer_group,
        name,
    )


# Builds a consumer that a test controls round by round.
def make_consumer(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    name: str = "test",
    on_job_created: Callable[[], None] = lambda: None,
) -> DispatchConsumerService:
    """Return a consumer service.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the messages.
        settings: Settings of the test.
        name: Name of the consumer.
        on_job_created: What happens after a new job was saved.
    """
    return DispatchConsumerService(
        create_session_factory(engine),
        make_stream(redis, settings, name),
        create_tracking_notifier(settings, redis),
        on_job_created,
        settings,
        name,
    )


# Builds a scheduler that a test controls round by round.
def make_dispatcher(
    engine: AsyncEngine, redis: Redis, settings: Settings, name: str = "test"
) -> DispatchService:
    """Return a dispatch service.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the rider positions.
        settings: Settings of the test.
        name: Name of the worker in the logs.
    """
    return DispatchService(
        create_session_factory(engine),
        lambda session: create_rider_location_service(settings, session, redis),
        create_tracking_notifier(settings, redis),
        settings,
        name,
    )


# Runs something during the search.
def interrupt_search(
    monkeypatch: pytest.MonkeyPatch, action: Callable[[], Awaitable[Any]]
) -> None:
    """Call ``action`` after riders were found and before offers are saved.

    Only the first search is interrupted.

    Args:
        monkeypatch: Pytest helper that undoes the change.
        action: What happens at that moment.
    """
    real_search = RiderLocationService.find_nearby_riders
    is_first = True

    # Searches normally, then acts.
    async def search_and_act(
        service: RiderLocationService, *values: Any, **options: Any
    ) -> list[NearbyRider]:
        """Return the real result after running the action.

        Args:
            service: Service that was called.
            *values: Search centre.
            **options: Limits of the search.
        """
        nonlocal is_first
        riders = await real_search(service, *values, **options)
        if is_first:
            is_first = False
            await action()
        return riders

    monkeypatch.setattr(RiderLocationService, "find_nearby_riders", search_and_act)
