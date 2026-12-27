"""Integration tests for the repair of lost messages and the cleanup of Redis."""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.postgres import create_session_factory
from app.db.redis import create_redis_client
from app.dependencies.riders import create_rider_location_service
from app.dependencies.tracking import create_tracking_notifier
from app.exceptions.dispatch import RedisUnavailableError
from app.models import DispatchJob, Order, OutboxEvent
from app.models.enums import DispatchStatus, OrderStatus
from app.repositories.redis_streams import DispatchStreamMonitor
from app.schemas.dispatch import DispatchMessage
from app.services.maintenance import DispatchReconciler, RedisCleanup
from app.services.tracking_notifier import TrackingNotifier
from tests.integration.database import wait_until_blocked
from tests.integration.dispatch import (
    add_job,
    add_ready_order,
    load_job,
    load_order,
    load_pending,
    make_consumer,
    make_dispatcher,
    make_stream,
    send_message,
)
from tests.integration.factories import cancelled_and_refunded, make_rider
from tests.integration.outbox import make_publisher, stream_key
from tests.integration.rider_locations import (
    RESTAURANT_LATITUDE,
    RESTAURANT_LONGITUDE,
    make_repository,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]


# Builds a reconciler that a test controls round by round.
def make_reconciler(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    on_job_created: Callable[[], None] = lambda: None,
    notifier: TrackingNotifier | None = None,
    **changes: Any,
) -> DispatchReconciler:
    """Return a reconciler.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        on_job_created: What happens after a repair.
        notifier: Tells the customers. A real one when omitted.
        **changes: Settings that differ from those of the test.
    """
    settings = settings.model_copy(update=changes)
    return DispatchReconciler(
        create_session_factory(engine),
        notifier or create_tracking_notifier(settings, redis),
        on_job_created,
        settings,
        "test",
    )


# Saves an order whose message was lost long ago.
async def add_forgotten_order(
    engine: AsyncEngine, seconds: float = 3600, **overrides: Any
) -> DispatchMessage:
    """Create a READY order whose event was published, but never received.

    Args:
        engine: Engine connected to the test database.
        seconds: How long ago the event was published.
        **overrides: Order values that replace the defaults.

    Returns:
        The message that was lost.
    """
    message = await add_ready_order(engine, **overrides)
    age = timedelta(seconds=seconds)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == message.event_id)
            .values(published_at=func.now() - age, available_at=func.now() - age)
        )
    return message


# Counts jobs.
async def count_jobs(engine: AsyncEngine, order_id: uuid.UUID) -> int:
    """Return the number of dispatch jobs of an order.

    Args:
        engine: Engine connected to the test database.
        order_id: The order.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(func.count())
            .select_from(DispatchJob)
            .where(DispatchJob.order_id == order_id)
        )


# --- Repairing lost messages ---


# The purpose of the whole mechanism, with the real publisher and worker services.
async def test_order_survives_the_loss_of_the_stream(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """An order gets its offer although Redis lost the published message."""
    message = await add_ready_order(engine)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == message.event_id)
            .values(published_at=None)
        )
    await make_publisher(engine, redis, settings).publish_batch(stop)
    assert await redis.delete(stream_key(settings)) == 1

    consumer = make_consumer(engine, redis, settings)
    await consumer.consume(stop)
    assert await load_job(engine, message.order_id) is None

    reconciler = make_reconciler(
        engine, redis, settings, dispatch_reconcile_grace_seconds=0
    )
    await reconciler.reconcile(stop)

    job = await load_job(engine, message.order_id)
    assert job is not None
    assert job.event_id == message.event_id
    order = await load_order(engine, message.order_id)
    assert order.dispatch_status is DispatchStatus.SEARCHING
    # The scheduler continues with it like with any other job.
    assert await make_dispatcher(engine, redis, settings).process_due_jobs(stop)


# A repair must not look like something the scheduler finds only later.
async def test_repair_wakes_the_scheduler(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The callback runs once per created job, and not without one."""
    calls: list[str] = []
    reconciler = make_reconciler(
        engine, redis, settings, on_job_created=lambda: calls.append("wake")
    )
    await reconciler.reconcile(stop)
    assert calls == []
    await add_forgotten_order(engine)
    await reconciler.reconcile(stop)
    assert calls == ["wake"]


# A customer with an open stream should see that the search has begun.
async def test_repair_is_announced_to_the_customer(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """There is one notification per repaired order, and none without a repair."""
    notifier = AsyncMock(spec=TrackingNotifier)
    reconciler = make_reconciler(engine, redis, settings, notifier=notifier)
    message = await add_forgotten_order(engine)
    await reconciler.reconcile(stop)
    await reconciler.reconcile(stop)
    notifier.order_changed.assert_awaited_once_with(message.order_id)


# Normal delivery must be left alone.
async def test_young_events_are_left_to_the_normal_path(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Nothing happens before the grace period is over."""
    young = await add_forgotten_order(engine, seconds=50)
    old = await add_forgotten_order(engine, seconds=70)
    reconciler = make_reconciler(
        engine, redis, settings, dispatch_reconcile_grace_seconds=60
    )
    await reconciler.reconcile(stop)
    assert await count_jobs(engine, young.order_id) == 0
    assert await count_jobs(engine, old.order_id) == 1


# An event that was not sent yet is the business of the publisher.
async def test_unpublished_events_are_left_to_the_publisher(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A waiting event causes neither a job nor a report, however old it is."""
    message = await add_forgotten_order(engine)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == message.event_id)
            .values(published_at=None)
        )
    await make_reconciler(engine, redis, settings).reconcile(stop)
    assert await count_jobs(engine, message.order_id) == 0
    assert "needs a person" not in caplog.text


# The original message can still arrive.
async def test_late_message_after_the_repair_changes_nothing(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A message that was only delayed is recognised as a repetition."""
    message = await add_forgotten_order(engine)
    await make_reconciler(engine, redis, settings).reconcile(stop)
    before = await load_job(engine, message.order_id)

    await send_message(redis, settings, message)
    await make_consumer(engine, redis, settings).consume(stop)

    after = await load_job(engine, message.order_id)
    assert before is not None and after is not None
    assert (after.id, after.updated_at) == (before.id, before.updated_at)
    assert await load_pending(redis, settings) == {}


# Several workers repair at the same time.
async def test_simultaneous_repairs_create_one_job_each(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Four workers and the original messages together create one job per order."""
    messages = [await add_forgotten_order(engine) for _ in range(8)]
    for message in messages:
        await send_message(redis, settings, message)
    woken: list[None] = []
    await asyncio.gather(
        *(
            make_reconciler(
                engine, redis, settings, on_job_created=lambda: woken.append(None)
            ).reconcile(stop)
            for _ in range(4)
        ),
        make_consumer(engine, redis, settings, "a").consume(stop),
        make_consumer(engine, redis, settings, "b").consume(stop),
    )
    for message in messages:
        assert await count_jobs(engine, message.order_id) == 1
    # Each job was created by exactly one of them.
    assert len(woken) <= len(messages)


# The decision is made under the lock, not by the search.
async def test_order_that_changes_meanwhile_is_not_dispatched(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """An order that is cancelled between the search and the repair gets no job."""
    message = await add_forgotten_order(engine)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            text("SELECT FROM orders WHERE id = :id FOR UPDATE"),
            {"id": message.order_id},
        )
        repair = asyncio.create_task(
            make_reconciler(engine, redis, settings).reconcile(stop)
        )
        await wait_until_blocked(engine)
        await session.execute(
            update(Order)
            .where(Order.id == message.order_id)
            .values(cancelled_and_refunded())
        )
    await repair
    assert await count_jobs(engine, message.order_id) == 0


# Orders that need no rider.
@pytest.mark.parametrize(
    ("status", "dispatch_status"),
    [
        (OrderStatus.READY, DispatchStatus.ASSIGNED),
        (OrderStatus.PICKED_UP, DispatchStatus.ASSIGNED),
        (OrderStatus.DELIVERED, DispatchStatus.COMPLETED),
        (OrderStatus.CANCELLED, DispatchStatus.NOT_STARTED),
        (OrderStatus.ACCEPTED, DispatchStatus.NOT_STARTED),
    ],
)
async def test_other_orders_get_no_job(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    status: OrderStatus,
    dispatch_status: DispatchStatus,
) -> None:
    """Assigned, finished and unprepared orders are never dispatched.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        stop: Signal that nobody has set.
        status: Status of the order.
        dispatch_status: Dispatch status of the order.
    """
    has_rider = dispatch_status in (DispatchStatus.ASSIGNED, DispatchStatus.COMPLETED)
    values: dict[str, Any] = {"current_status": status}
    if status is OrderStatus.CANCELLED:
        values = cancelled_and_refunded()
    if has_rider:
        values["rider"] = make_rider()
    message = await add_forgotten_order(
        engine, dispatch_status=dispatch_status, **values
    )
    await make_reconciler(engine, redis, settings).reconcile(stop)
    assert await count_jobs(engine, message.order_id) == 0


# A search that is already running is not started again.
async def test_running_search_is_not_touched(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """An order with a job keeps it unchanged."""
    order_id = await add_job(engine)
    before = await load_job(engine, order_id)
    await make_reconciler(
        engine, redis, settings, dispatch_reconcile_grace_seconds=0
    ).reconcile(stop)
    after = await load_job(engine, order_id)
    assert before is not None and after is not None
    assert (after.id, after.updated_at) == (before.id, before.updated_at)


# Work is limited per round.
async def test_repairs_happen_in_batches(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A round repairs the oldest orders first and says whether more may wait."""
    messages = [
        await add_forgotten_order(engine, seconds=3600 - number) for number in range(3)
    ]
    reconciler = make_reconciler(
        engine, redis, settings, dispatch_reconcile_batch_size=2
    )
    assert await reconciler.reconcile(stop) is True
    counts = [await count_jobs(engine, message.order_id) for message in messages]
    assert counts == [1, 1, 0]
    assert await reconciler.reconcile(stop) is False
    assert await count_jobs(engine, messages[2].order_id) == 1


# Nothing is invented.
@pytest.mark.parametrize("problem", ["missing", "rejected"])
async def test_order_without_usable_event_is_reported_once(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    problem: str,
) -> None:
    """An inconsistent order is logged for a person, and gets no job.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        stop: Signal that nobody has set.
        caplog: Records the log.
        problem: What is wrong with the event.
    """
    broken = await add_forgotten_order(engine)
    healthy = await add_forgotten_order(engine)
    async with AsyncSession(engine) as session, session.begin():
        if problem == "missing":
            await session.execute(
                delete(OutboxEvent).where(OutboxEvent.id == broken.event_id)
            )
        else:
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id == broken.event_id)
                .values(published_at=None, rejected_at=func.now())
            )
        await session.execute(
            text(
                "UPDATE orders SET updated_at = now() - interval '1 hour' "
                "WHERE id = :id"
            ),
            {"id": broken.order_id},
        )
    reconciler = make_reconciler(engine, redis, settings)
    with caplog.at_level(logging.ERROR):
        await reconciler.reconcile(stop)
        await reconciler.reconcile(stop)
    reports = [r for r in caplog.records if "needs a person" in r.getMessage()]
    assert [record.order_id for record in reports] == [str(broken.order_id)]
    assert await count_jobs(engine, broken.order_id) == 0
    # It does not keep the others from being repaired.
    assert await count_jobs(engine, healthy.order_id) == 1


# Ctrl+C.
async def test_stop_ends_the_repairs_early(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """After the signal, no further order is started."""
    message = await add_forgotten_order(engine)
    stop.set()
    assert await make_reconciler(engine, redis, settings).reconcile(stop) is False
    assert await count_jobs(engine, message.order_id) == 0


# --- Removing riders ---


# Builds a cleanup that a test controls round by round.
def make_cleanup(engine: AsyncEngine, redis: Redis, settings: Settings) -> RedisCleanup:
    """Return a cleanup.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the positions and the stream.
        settings: Settings of the test.
    """
    return RedisCleanup(
        create_session_factory(engine),
        lambda session: create_rider_location_service(settings, session, redis),
        make_stream(redis, settings, "cleanup"),
        settings,
    )


# Saves the position of somebody, as if it had been sent some time ago.
async def add_position(redis: Redis, settings: Settings, age_seconds: float) -> str:
    """Store a position with a given age.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
        age_seconds: Seconds since the last location.

    Returns:
        ID of the rider.
    """
    rider_id = uuid.uuid4()
    await make_repository(redis, settings).save(
        rider_id, RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE, add_unknown=True
    )
    key = f"{settings.redis_key_prefix}:riders:last_seen"
    await redis.zincrby(key, -age_seconds * 1000, str(rider_id))
    return str(rider_id)


# Lists the riders in both indexes.
async def read_riders(redis: Redis, settings: Settings) -> set[str]:
    """Return the stored riders, and check that both indexes agree.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
    """
    prefix = settings.redis_key_prefix
    places = await redis.zrange(f"{prefix}:riders:geo", 0, -1)
    times = await redis.zrange(f"{prefix}:riders:last_seen", 0, -1)
    assert set(places) == set(times)
    return set(places)


# Offline and removed are two different things.
async def test_cleanup_removes_only_riders_who_are_gone_for_long(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A rider who has just gone offline keeps the last position for a while."""
    online = await add_position(redis, settings, 10)
    offline = await add_position(redis, settings, 120)
    gone = await add_position(redis, settings, 660)

    assert await make_cleanup(engine, redis, settings).clean_up(stop) is False

    assert await read_riders(redis, settings) == {online, offline}
    assert gone not in await read_riders(redis, settings)
    # Being stored does not make anybody eligible.
    riders, _ = await make_repository(redis, settings).search(
        RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE, 3, 10
    )
    assert [str(rider.rider_id) for rider in riders] == [online]


# A rider returns at the very moment of the cleanup.
async def test_cleanup_never_removes_a_fresh_location(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Whatever the sequence is, a rider who has just sent a location is stored."""
    riders = [uuid.UUID(await add_position(redis, settings, 3600)) for _ in range(300)]
    repository = make_repository(redis, settings)
    cleanup = make_cleanup(engine, redis, settings)

    # Lets a rider come back.
    async def come_back(rider_id: uuid.UUID) -> None:
        """Send a location as the service does.

        Args:
            rider_id: The rider.
        """
        for add_unknown in (False, True):
            if await repository.save(
                rider_id,
                RESTAURANT_LATITUDE,
                RESTAURANT_LONGITUDE,
                add_unknown=add_unknown,
            ):
                return

    returning = riders[::2]
    await asyncio.gather(
        *(come_back(rider_id) for rider_id in returning),
        *(cleanup.clean_up(stop) for _ in range(3)),
    )
    await cleanup.clean_up(stop)
    assert await read_riders(redis, settings) == {str(r) for r in returning}


# An outage is not a mistake in the code.
async def test_cleanup_reports_an_outage_as_such(
    engine: AsyncEngine, settings: Settings, stop: asyncio.Event
) -> None:
    """Without Redis, the worker gets the error that makes it pause."""
    unreachable = settings.model_copy(
        update={"redis_url": type(settings.redis_url)("redis://127.0.0.1:1/0")}
    )
    client = create_redis_client(unreachable)
    started_at = time.monotonic()
    with pytest.raises(RedisUnavailableError):
        await make_cleanup(engine, client, unreachable).clean_up(stop)
    assert time.monotonic() - started_at < 10
    await client.aclose()


# --- Finished messages ---


# Fills the stream quickly. What the messages say does not matter here.
async def fill_stream(redis: Redis, settings: Settings, count: int) -> list[str]:
    """Append many messages.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
        count: Number of messages.

    Returns:
        Their entry IDs, the oldest first.
    """
    async with redis.pipeline(transaction=False) as pipe:
        for number in range(count):
            pipe.xadd(stream_key(settings), {"number": number})
        return await pipe.execute()


# Reads the numbers of the control center.
async def read_stream(redis: Redis, settings: Settings) -> tuple[int, int | None, int]:
    """Return the length, and the undelivered and the unconfirmed messages.

    Args:
        redis: Client connected directly to Redis.
        settings: Settings of the test.
    """
    state = await DispatchStreamMonitor(
        redis,
        settings.redis_key_prefix,
        settings.dispatch_stream_name,
        settings.dispatch_consumer_group,
    ).read()
    return state.entries, state.undelivered, state.unconfirmed


# Finished, unconfirmed and undelivered messages at the same time.
async def test_only_finished_messages_are_removed(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Whatever still needs a worker stays, however old it is."""
    short = settings.model_copy(update={"dispatch_stream_max_length": 100})
    stream = make_stream(redis, settings, "worker")
    await stream.ensure_group()
    entry_ids = await fill_stream(redis, settings, 1000)
    # The first 800 are given to a worker, which confirms all except two.
    received = await stream.read_new(800, 10)
    unconfirmed = {entry_ids[50], entry_ids[420]}
    for entry in received:
        if entry.id not in unconfirmed:
            await stream.acknowledge(entry.id)

    await make_cleanup(engine, redis, short).clean_up(stop)

    stored = {entry_id for entry_id, _ in await redis.xrange(stream_key(settings))}
    assert unconfirmed <= stored
    assert set(entry_ids[800:]) <= stored
    assert len(stored) < 1000
    # The numbers are still right after the removal.
    assert await read_stream(redis, settings) == (len(stored), 200, 2)
    # Another worker can take the unconfirmed messages over, with their content.
    other = make_stream(redis, settings, "other")
    taken_over = await other.reclaim(10, 0)
    assert {entry.id: entry.fields for entry in taken_over} == {
        entry_ids[50]: {"number": "50"},
        entry_ids[420]: {"number": "420"},
    }


# The worst moment for a mistake: nobody has read anything for hours.
async def test_a_long_queue_is_never_shortened(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Messages that nobody has received stay, even far above the limit."""
    short = settings.model_copy(update={"dispatch_stream_max_length": 100})
    await make_stream(redis, settings, "worker").ensure_group()
    await fill_stream(redis, settings, 1000)

    await make_cleanup(engine, redis, short).clean_up(stop)

    assert await read_stream(redis, settings) == (1000, 1000, 0)


# The normal case after some days.
async def test_the_newest_messages_stay(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """At least as many as wanted remain, and at most one block of 100 more."""
    short = settings.model_copy(update={"dispatch_stream_max_length": 250})
    stream = make_stream(redis, settings, "worker")
    await stream.ensure_group()
    entry_ids = await fill_stream(redis, settings, 1000)
    for entry in await stream.read_new(1000, 10):
        await stream.acknowledge(entry.id)

    await make_cleanup(engine, redis, short).clean_up(stop)

    entries, undelivered, unconfirmed = await read_stream(redis, settings)
    assert 250 <= entries < 350
    assert (undelivered, unconfirmed) == (0, 0)
    [(newest, _)] = await redis.xrevrange(stream_key(settings), count=1)
    assert newest == entry_ids[-1]
