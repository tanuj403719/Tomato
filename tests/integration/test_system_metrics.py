"""Tests of the numbers about all queues, with real PostgreSQL and Redis."""

import asyncio
import uuid
from datetime import timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import DispatchJob, RejectedMessage
from app.repositories import system_metrics
from app.repositories.redis_streams import DispatchStreamMonitor, StreamState
from app.repositories.system_metrics import (
    DatabaseMetrics,
    RefundBacklog,
    SystemMetricsRepository,
)
from tests.integration.acceptance import offer_order
from tests.integration.dispatch import (
    add_job,
    add_ready_order,
    make_stream,
    send_message,
)
from tests.integration.outbox import add_events, make_available
from tests.integration.refunds import (
    FakeProvider,
    add_paid_orders,
    make_refunds,
    make_timeouts,
)
from tests.integration.rider_locations import add_riders

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]


# Reads all queues in PostgreSQL.
async def read_metrics(engine: AsyncEngine) -> DatabaseMetrics:
    """Return the committed state of the queues.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session:
        return await SystemMetricsRepository(session).read()


# Builds the observer of the stream.
def make_monitor(redis: Redis, settings: Settings) -> DispatchStreamMonitor:
    """Return a monitor for the stream of the current test.

    Args:
        redis: Client for the Redis server.
        settings: Settings of the test.
    """
    return DispatchStreamMonitor(
        redis,
        settings.redis_key_prefix,
        settings.dispatch_stream_name,
        settings.dispatch_consumer_group,
    )


# Checks what counts as waiting, due and retrying.
async def test_outbox_backlog(engine: AsyncEngine) -> None:
    """Published and rejected events are finished. A planned retry is not due yet."""
    empty = (await read_metrics(engine)).outbox
    assert (empty.waiting, empty.due, empty.retrying) == (0, 0, 0)
    assert empty.oldest_age_seconds is None

    await add_events(engine, 2)
    await add_events(engine, published_at=func.now())
    await add_events(engine, rejected_at=func.now(), last_error="Invalid payload")
    [later] = await add_events(
        engine,
        attempt_count=3,
        available_at=func.now() + timedelta(minutes=1),
        created_at=func.now() - timedelta(minutes=5),
    )

    outbox = (await read_metrics(engine)).outbox
    assert (outbox.waiting, outbox.due, outbox.retrying) == (3, 2, 1)
    assert outbox.oldest_age_seconds is not None
    assert 300 <= outbox.oldest_age_seconds < 330

    await make_available(engine, later)
    assert (await read_metrics(engine)).outbox.due == 3


# Checks unfinished, due and failing searches.
async def test_job_backlog(engine: AsyncEngine) -> None:
    """Waiting for a rider's answer is no backlog, and reasons are grouped."""
    await add_job(engine)
    failing = [await add_job(engine) for _ in range(3)]
    waiting = await add_job(engine)
    finished = await add_job(engine)
    async with AsyncSession(engine) as session, session.begin():
        for order_id, reason in zip(failing, ["A", "B", "B"], strict=True):
            await session.execute(
                update(DispatchJob)
                .where(DispatchJob.order_id == order_id)
                .values(failure_count=1, last_error=reason)
            )
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.order_id == waiting)
            .values(available_at=func.now() + timedelta(seconds=30))
        )
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.order_id == finished)
            .values(finished_at=func.now())
        )

    jobs = (await read_metrics(engine)).jobs

    assert (jobs.unfinished, jobs.due, jobs.failing) == (5, 4, 3)
    assert jobs.reasons == [("B", 2), ("A", 1)]


# Checks how far the money of cancelled orders is.
@pytest.mark.usefixtures("no_old_refunds")
async def test_refund_backlog(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Finished refunds do not count. One that needs a person is counted separately."""
    assert (await read_metrics(engine)).refunds == RefundBacklog(0, 0, 0, 0)
    await add_paid_orders(engine, 4, seconds_left=-1)
    await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)
    assert (await read_metrics(engine)).refunds == RefundBacklog(4, 4, 0, 0)

    # One of them fails and is tried again later.
    one = settings.model_copy(update={"dispatch_job_batch_size": 1})
    provider = FakeProvider(failures=1)
    await make_refunds(engine, redis, one, provider).process_due_refunds(stop)
    assert (await read_metrics(engine)).refunds == RefundBacklog(4, 3, 1, 0)

    # One fails for good, and one succeeds.
    hopeless = one.model_copy(update={"refund_max_attempts": 1})
    await make_refunds(
        engine, redis, hopeless, FakeProvider(failures=1)
    ).process_due_refunds(stop)
    await make_refunds(engine, redis, one, FakeProvider()).process_due_refunds(stop)
    assert (await read_metrics(engine)).refunds == RefundBacklog(2, 1, 1, 1)


# Checks open and overdue offers.
async def test_offer_backlog(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """An offer whose time is over is not open, even if nobody has closed it yet."""
    before = (await read_metrics(engine)).offers
    riders = await add_riders(engine, redis, settings, [0.1, 0.2])

    await offer_order(engine, riders)
    await offer_order(engine, riders[:1], seconds_left=-1)

    offers = (await read_metrics(engine)).offers
    assert (offers.open - before.open, offers.overdue - before.overdue) == (2, 1)


# Checks that counting has an end.
async def test_rejected_messages_are_counted_up_to_a_limit(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The latest time is always known, however many there are."""
    monkeypatch.setattr(system_metrics, "MAX_REJECTED_COUNTED", 2)
    async with AsyncSession(engine) as session, session.begin():
        session.add_all(
            RejectedMessage(stream=str(uuid.uuid4()), entry_id="1-0", reason="Test")
            for _ in range(3)
        )

    rejected = (await read_metrics(engine)).rejected

    assert rejected.count == 2
    assert rejected.latest_at is not None


# Checks three numbers that are easily confused.
async def test_stream_length_lag_and_pending_are_different(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """A message is undelivered, then unconfirmed, and then only part of the length."""
    monitor = make_monitor(redis, settings)
    # Nothing was ever published: that is known, so it is zero and not "unavailable".
    assert await monitor.read() == StreamState(0, undelivered=0, unconfirmed=0)

    message = await add_ready_order(engine)
    await send_message(redis, settings, message)
    # No worker has ever run, so there is not even a group.
    assert await monitor.read() == StreamState(1, undelivered=1, unconfirmed=0)

    stream = make_stream(redis, settings, "test")
    assert await stream.ensure_group()
    await send_message(redis, settings, message)
    assert await monitor.read() == StreamState(2, undelivered=2, unconfirmed=0)

    first, _second = await stream.read_new(10, 10)
    assert await monitor.read() == StreamState(2, undelivered=0, unconfirmed=2)

    await stream.acknowledge(first.id)
    assert await monitor.read() == StreamState(2, undelivered=0, unconfirmed=1)
