"""Tests of turning stream messages into jobs, with real PostgreSQL and Redis."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.postgres import create_postgres_engine
from app.exceptions.dispatch import RedisUnavailableError
from app.models import Order
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.redis_streams import DispatchConsumerRepository
from tests.integration.dispatch import (
    add_ready_order,
    age_pending,
    load_job,
    load_offers,
    load_order,
    load_pending,
    load_rejections,
    make_consumer,
    make_dispatcher,
    make_stream,
    send_message,
)
from tests.integration.factories import make_rider
from tests.integration.outbox import make_publisher, stream_key
from tests.integration.rider_locations import add_riders

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_jobs")]


# --- The consumer group ---


# Checks a group that is created late.
async def test_new_group_receives_messages_published_before_it(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Messages wait in the stream until the first worker ever starts."""
    messages = [await add_ready_order(engine) for _ in range(2)]
    for message in messages:
        await send_message(redis, settings, message)

    await make_consumer(engine, redis, settings).consume(stop)

    for message in messages:
        assert await load_job(engine, message.order_id) is not None
    # Reading and confirming deletes nothing.
    assert await redis.xlen(stream_key(settings)) == 2


# Checks a worker that joins later.
async def test_existing_group_keeps_its_progress(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The second worker receives only what is new."""
    first, second = [await add_ready_order(engine) for _ in range(2)]
    await send_message(redis, settings, first)
    await make_consumer(engine, redis, settings, "first").consume(stop)
    entry_id = await send_message(redis, settings, second)

    with caplog.at_level(logging.INFO, logger="app"):
        await make_consumer(engine, redis, settings, "second").consume(stop)

    assert await load_job(engine, second.order_id) is not None
    handled = [
        record.entry_id
        for record in caplog.records
        if record.message == "Message acknowledged" and record.worker == "second"
    ]
    assert handled == [entry_id]
    [group] = await redis.xinfo_groups(stream_key(settings))
    assert (group["entries-read"], group["last-delivered-id"]) == (2, entry_id)


# Checks workers that start at the same moment.
async def test_simultaneous_initialization_creates_one_group(
    redis: Redis, settings: Settings
) -> None:
    """One worker creates the group, and the others use it without an error."""
    streams = [make_stream(redis, settings, f"worker-{n}") for n in range(8)]

    created = await asyncio.gather(*(stream.ensure_group() for stream in streams))

    assert sorted(created) == [False] * 7 + [True]
    assert len(await redis.xinfo_groups(stream_key(settings))) == 1


# Checks that only the expected error is ignored.
async def test_other_group_errors_are_reported(
    redis: Redis, settings: Settings
) -> None:
    """A key that is not a stream is a problem and not an existing group."""
    await redis.set(stream_key(settings), "not a stream")

    with pytest.raises(ResponseError, match="WRONGTYPE"):
        await make_stream(redis, settings, "test").ensure_group()


# Checks a Redis server that lost its data.
async def test_lost_group_is_created_again(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A running worker notices the loss and continues with new messages."""
    consumer = make_consumer(engine, redis, settings)
    await consumer.consume(stop)
    await redis.delete(stream_key(settings))
    message = await add_ready_order(engine)
    await send_message(redis, settings, message)

    with pytest.raises(RedisUnavailableError, match="ResponseError"):
        await consumer.consume(stop)
    await consumer.consume(stop)

    assert await load_job(engine, message.order_id) is not None


# Checks what a waiting worker occupies.
async def test_waiting_for_messages_uses_no_database_connection(
    redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """During the blocking read, every connection is in the pool."""
    slow = settings.model_copy(update={"dispatch_stream_block_ms": 500})
    pooled = create_postgres_engine(slow)
    try:
        waiting = asyncio.create_task(make_consumer(pooled, redis, slow).consume(stop))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        assert pooled.pool.checkedout() == 0
        await waiting
    finally:
        await pooled.dispose()


# --- Valid messages ---


# Checks the way from the publisher to the job.
async def test_published_event_starts_one_search(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The order has a job that is due, and nothing else was decided."""
    message = await add_ready_order(engine)
    publisher_stream = make_publisher(engine, redis, settings)._stream
    entry_id = await publisher_stream.add(message)

    with caplog.at_level(logging.INFO, logger="app"):
        await make_consumer(engine, redis, settings).consume(stop)

    job = await load_job(engine, message.order_id)
    assert job.event_id == message.event_id
    assert (job.offer_round, job.failure_count) == (0, 0)
    assert (job.claim_token, job.finished_at) == (None, None)
    assert job.available_at <= datetime.now(UTC)
    order = await load_order(engine, message.order_id)
    assert order.dispatch_status is DispatchStatus.SEARCHING
    assert order.current_status is OrderStatus.READY
    assert order.rider_id is None
    assert await load_offers(engine, message.order_id) == []
    assert await load_pending(redis, settings) == {}
    assert [r.message for r in caplog.records] == [
        "Consumer group ready",
        "Messages received",
        "Dispatch job created",
        "Message acknowledged",
    ]
    assert caplog.records[2].order_id == str(message.order_id)
    assert caplog.records[2].event_id == str(message.event_id)
    assert caplog.records[2].entry_id == entry_id


# Checks a repeated message at a late time.
async def test_duplicates_change_nothing(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While a rider has an offer, a duplicate does not restart the search."""
    message = await add_ready_order(engine)
    await add_riders(engine, redis, settings, [1])
    consumer = make_consumer(engine, redis, settings)
    await send_message(redis, settings, message)
    await consumer.consume(stop)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)
    job_before = await load_job(engine, message.order_id)
    order_before = await load_order(engine, message.order_id)
    assert order_before.dispatch_status is DispatchStatus.OFFER_PENDING

    await send_message(redis, settings, message)
    await send_message(redis, settings, message)
    with caplog.at_level(logging.INFO, logger="app"):
        await consumer.consume(stop)

    assert caplog.messages.count("Duplicate event recognized") == 2
    job = await load_job(engine, message.order_id)
    assert (job.id, job.updated_at) == (job_before.id, job_before.updated_at)
    order = await load_order(engine, message.order_id)
    assert order.updated_at == order_before.updated_at
    assert len(await load_offers(engine, message.order_id)) == 1
    assert await load_pending(redis, settings) == {}


# Checks that nobody has to wait for the next regular look at the jobs.
async def test_only_new_jobs_wake_the_scheduler(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The callback runs after the commit, and not for a repeated message."""
    message = await add_ready_order(engine)
    calls: list[str] = []
    consumer = make_consumer(
        engine, redis, settings, on_job_created=lambda: calls.append("wake")
    )
    await send_message(redis, settings, message)
    await consumer.consume(stop)
    assert calls == ["wake"]
    await send_message(redis, settings, message)
    await consumer.consume(stop)
    assert calls == ["wake"]


# Checks duplicates that are handled at the same moment.
async def test_concurrent_consumers_create_one_job_per_order(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Four workers share 40 messages about 10 orders."""
    messages = [await add_ready_order(engine) for _ in range(10)]
    # The four copies are next to each other, so different workers get them.
    for message in messages:
        for _ in range(4):
            await send_message(redis, settings, message)
    small = settings.model_copy(update={"dispatch_stream_read_count": 1})
    consumers = [make_consumer(engine, redis, small, f"c{n}") for n in range(4)]

    # Receives messages until none are left.
    async def work(number: int) -> None:
        """Run one consumer.

        Args:
            number: Number of the consumer.
        """
        for _ in range(41):
            await consumers[number].consume(stop)

    with caplog.at_level(logging.INFO, logger="app"):
        await asyncio.gather(*(work(number) for number in range(4)))

    assert caplog.messages.count("Dispatch job created") == 10
    assert caplog.messages.count("Duplicate event recognized") == 30
    assert await load_pending(redis, settings) == {}
    workers = {r.worker for r in caplog.records if r.message == "Message acknowledged"}
    assert workers == {"c0", "c1", "c2", "c3"}


# Checks an order that somebody else has taken care of.
@pytest.mark.parametrize(
    ("status", "dispatch_status"),
    [
        (OrderStatus.READY, DispatchStatus.ASSIGNED),
        (OrderStatus.DELIVERED, DispatchStatus.COMPLETED),
    ],
)
async def test_order_with_a_rider_needs_no_search(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    status: OrderStatus,
    dispatch_status: DispatchStatus,
) -> None:
    """The message is late but not wrong, so it is confirmed without a record."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        rider = make_rider()
        session.add(rider)
        await session.commit()
    message = await add_ready_order(
        engine,
        current_status=status,
        rider_id=rider.id,
        dispatch_status=dispatch_status,
    )
    await send_message(redis, settings, message)

    await make_consumer(engine, redis, settings).consume(stop)

    assert await load_job(engine, message.order_id) is None
    assert await load_rejections(engine, settings) == []
    assert await load_pending(redis, settings) == {}
    unchanged = await load_order(engine, message.order_id)
    assert unchanged.dispatch_status is dispatch_status


# --- Commit before acknowledgement ---


# Checks the state of PostgreSQL at the moment of XACK.
async def test_message_is_acknowledged_after_the_commit(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When XACK is sent, others can see the job and nothing is locked."""
    message = await add_ready_order(engine)
    await send_message(redis, settings, message)
    real_acknowledge = DispatchConsumerRepository.acknowledge
    seen: list[bool] = []

    # Looks at the job from another connection, then confirms.
    async def inspect_and_acknowledge(
        repository: DispatchConsumerRepository, entry_id: str
    ) -> None:
        """Record what is committed at this moment.

        Args:
            repository: Repository that was called.
            entry_id: Entry to confirm.
        """
        seen.append(await load_job(engine, message.order_id) is not None)
        async with AsyncSession(engine) as session:
            # NOWAIT raises an error if anyone holds a lock on the row.
            await session.get_one(
                Order, message.order_id, with_for_update={"nowait": True}
            )
        await real_acknowledge(repository, entry_id)

    monkeypatch.setattr(
        DispatchConsumerRepository, "acknowledge", inspect_and_acknowledge
    )

    await make_consumer(engine, redis, settings).consume(stop)

    assert seen == [True]


# Checks an outage of PostgreSQL in the middle of the transaction.
async def test_rollback_leaves_the_message_pending(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is half done, and the message is handled later."""
    message = await add_ready_order(engine)
    entry_id = await send_message(redis, settings, message)
    real_add_job = DispatchJobRepository.add_job

    # Saves the job, but then the connection breaks.
    async def add_and_fail(repository: DispatchJobRepository, *values: Any) -> None:
        """Insert the job and raise an error before the commit.

        Args:
            repository: Repository that was called.
            *values: Values of the job.

        Raises:
            ConnectionResetError: Always.
        """
        await real_add_job(repository, *values)
        raise ConnectionResetError

    consumer = make_consumer(engine, redis, settings)
    with monkeypatch.context() as patch:
        patch.setattr(DispatchJobRepository, "add_job", add_and_fail)
        with pytest.raises(ConnectionResetError):
            await consumer.consume(stop)

    assert await load_job(engine, message.order_id) is None
    order = await load_order(engine, message.order_id)
    assert order.dispatch_status is DispatchStatus.NOT_STARTED
    assert await load_pending(redis, settings) == {entry_id: "test"}

    # Not tried again at once, only after the idle time.
    await consumer.consume(stop)
    assert await load_job(engine, message.order_id) is None
    await age_pending(redis, settings)
    await consumer.consume(stop)
    assert await load_job(engine, message.order_id) is not None
    assert await load_pending(redis, settings) == {}


# --- Recovery ---


# Checks a worker that received messages and disappeared.
async def test_messages_of_a_crashed_worker_are_recovered(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another worker takes them over, but only after the idle time."""
    messages = [await add_ready_order(engine) for _ in range(5)]
    entry_ids = [await send_message(redis, settings, message) for message in messages]
    crashed = make_stream(redis, settings, "crashed")
    await crashed.ensure_group()
    await crashed.read_new(10, 10)
    small = settings.model_copy(update={"dispatch_stream_read_count": 2})
    consumer = make_consumer(engine, redis, small, "healthy")

    await consumer.consume(stop)
    assert await load_pending(redis, settings) == dict.fromkeys(entry_ids, "crashed")

    await age_pending(redis, settings)
    counts = []
    for _ in range(3):
        with caplog.at_level(logging.INFO, logger="app"):
            await consumer.consume(stop)
        counts.append(len(await load_pending(redis, settings)))
    assert counts == [3, 1, 0]
    assert caplog.messages.count("Pending messages recovered") == 3
    for message in messages:
        assert await load_job(engine, message.order_id) is not None


# Checks an abandoned message behind many that are being handled.
async def test_recovery_reaches_the_end_of_a_long_list(
    redis: Redis, settings: Settings
) -> None:
    """Redis looks at 10 entries per wanted message, so several calls are needed."""
    key, group = stream_key(settings), settings.dispatch_consumer_group
    stream = make_stream(redis, settings, "healthy")
    await stream.ensure_group()
    entry_ids = [await redis.xadd(key, {"n": n}) for n in range(26)]
    await make_stream(redis, settings, "busy").read_new(100, 10)
    await redis.xclaim(key, group, "busy", 0, entry_ids[-1:], idle=60_000, justid=True)

    found = [await stream.reclaim(1, 30_000) for _ in range(4)]

    assert [[entry.id for entry in entries] for entries in found] == [
        [], [], entry_ids[-1:], [],
    ]  # fmt: skip


# Checks a crash at the worst moment.
async def test_crash_between_commit_and_acknowledgement_is_harmless(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The message comes again and is recognised by the job in PostgreSQL."""
    message = await add_ready_order(engine)
    entry_id = await send_message(redis, settings, message)

    # Stands in for a crash.
    async def fail(*_arguments: Any) -> None:
        """Raise an error instead of confirming.

        Raises:
            ConnectionResetError: Always.
        """
        raise ConnectionResetError

    with monkeypatch.context() as patch:
        patch.setattr(DispatchConsumerRepository, "acknowledge", fail)
        with pytest.raises(RedisUnavailableError):
            await make_consumer(engine, redis, settings, "crashed").consume(stop)
    job = await load_job(engine, message.order_id)
    assert job is not None
    assert await load_pending(redis, settings) == {entry_id: "crashed"}

    await age_pending(redis, settings)
    with caplog.at_level(logging.INFO, logger="app"):
        await make_consumer(engine, redis, settings, "healthy").consume(stop)

    assert "Duplicate event recognized" in caplog.messages
    assert (await load_job(engine, message.order_id)).updated_at == job.updated_at
    assert await load_pending(redis, settings) == {}


# Checks a worker that needs too much time.
async def test_worker_stops_before_others_take_its_messages(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Without enough time for a message, it is not even started."""
    message = await add_ready_order(engine)
    entry_id = await send_message(redis, settings, message)
    # Two operations of 5 seconds would not fit.
    hurried = settings.model_copy(update={"dispatch_pending_idle_timeout_seconds": 9})

    await make_consumer(engine, redis, hurried).consume(stop)

    assert await load_pending(redis, settings) == {entry_id: "test"}
    assert await load_job(engine, message.order_id) is None


# Checks a request to stop in the middle of a batch.
async def test_stopping_finishes_only_the_current_message(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first message is complete, and the others stay pending."""
    messages = [await add_ready_order(engine) for _ in range(3)]
    entry_ids = [await send_message(redis, settings, message) for message in messages]
    real_add_job = DispatchJobRepository.add_job

    # Requests the stop while a job is being saved.
    async def stop_and_add(
        repository: DispatchJobRepository, *values: Any
    ) -> uuid.UUID:
        """Set the flag, then insert the job.

        Args:
            repository: Repository that was called.
            *values: Values of the job.
        """
        stop.set()
        return await real_add_job(repository, *values)

    monkeypatch.setattr(DispatchJobRepository, "add_job", stop_and_add)

    await make_consumer(engine, redis, settings).consume(stop)

    jobs = [await load_job(engine, message.order_id) for message in messages]
    assert [job is not None for job in jobs] == [True, False, False]
    assert (await load_pending(redis, settings)).keys() == set(entry_ids[1:])


# --- Invalid messages ---


# Checks messages that contradict themselves or PostgreSQL.
@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"schema_version": "2"}, "Unsupported schema version"),
        ({"schema_version": None}, "Unsupported schema version"),
        ({"event_type": "SECRET"}, "Unknown event type"),
        ({"order_id": None}, "Invalid fields: order_id"),
        (
            {"order_id": "SECRET", "created_at": "SECRET"},
            "Invalid fields: created_at, order_id",
        ),
        ({"event_id": "SECRET"}, "Invalid fields: event_id"),
        (
            {"event_id": str(uuid.uuid4())},
            "Event and order do not belong together",
        ),
        (
            {"order_id": str(uuid.uuid4())},
            "Event and order do not belong together",
        ),
        (
            {"restaurant_id": str(uuid.uuid4())},
            "Order belongs to another restaurant",
        ),
    ],
)
async def test_invalid_message_is_recorded_and_confirmed(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, str | None],
    reason: str,
) -> None:
    """PostgreSQL remembers the reason, and no received value is repeated."""
    message = await add_ready_order(engine)
    entry_id = await send_message(redis, settings, message, **overrides)

    with caplog.at_level(logging.INFO, logger="app"):
        await make_consumer(engine, redis, settings).consume(stop)

    [rejection] = await load_rejections(engine, settings)
    assert (rejection.entry_id, rejection.reason) == (entry_id, reason)
    sent_event_id = overrides.get("event_id", str(message.event_id))
    assert rejection.event_id == (
        None if sent_event_id == "SECRET" else uuid.UUID(sent_event_id)
    )
    assert await load_pending(redis, settings) == {}
    assert await load_job(engine, message.order_id) is None
    order = await load_order(engine, message.order_id)
    assert order.dispatch_status is DispatchStatus.NOT_STARTED
    assert "Message rejected" in caplog.messages
    assert "SECRET" not in str([vars(record) for record in caplog.records])


# Checks a message about an order that is not ready.
async def test_order_that_is_not_ready_is_refused(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The state in PostgreSQL decides, not the message."""
    message = await add_ready_order(
        engine,
        current_status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        paid_at=None,
    )
    await send_message(redis, settings, message)

    await make_consumer(engine, redis, settings).consume(stop)

    [rejection] = await load_rejections(engine, settings)
    assert rejection.reason == "Order is not ready"
    assert await load_job(engine, message.order_id) is None


# Checks an event that belongs to another order.
async def test_event_of_another_order_is_refused(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Two real IDs that do not belong together start no search."""
    message, other = [await add_ready_order(engine) for _ in range(2)]
    await send_message(redis, settings, message, order_id=str(other.order_id))

    await make_consumer(engine, redis, settings).consume(stop)

    [rejection] = await load_rejections(engine, settings)
    assert rejection.reason == "Event and order do not belong together"
    assert await load_job(engine, message.order_id) is None
    assert await load_job(engine, other.order_id) is None


# Checks that problems stay with the message that caused them.
async def test_failing_messages_do_not_block_others(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an invalid and a failing message, the third one gets its job."""
    invalid, failing, valid = [await add_ready_order(engine) for _ in range(3)]
    await send_message(redis, settings, invalid, order_id="?")
    failing_entry = await send_message(redis, settings, failing)
    await send_message(redis, settings, valid)
    real_add_job = DispatchJobRepository.add_job

    # Contains a mistake that only one order triggers.
    async def add_or_fail(
        repository: DispatchJobRepository, order_id: uuid.UUID, event_id: uuid.UUID
    ) -> uuid.UUID:
        """Insert a job unless it belongs to the unlucky order.

        Args:
            repository: Repository that was called.
            order_id: Order of the job.
            event_id: Event of the job.

        Raises:
            RuntimeError: For one order.
        """
        if order_id == failing.order_id:
            raise RuntimeError("bug")
        return await real_add_job(repository, order_id, event_id)

    monkeypatch.setattr(DispatchJobRepository, "add_job", add_or_fail)

    await make_consumer(engine, redis, settings).consume(stop)

    assert await load_job(engine, valid.order_id) is not None
    assert len(await load_rejections(engine, settings)) == 1
    # Not confirmed and not rejected: a corrected worker can still handle it.
    assert (await load_pending(redis, settings)).keys() == {failing_entry}


# Checks a rejection that is repeated after a crash.
async def test_repeated_rejection_is_recorded_once(
    engine: AsyncEngine, settings: Settings
) -> None:
    """The same entry of the same stream has one record."""
    for _ in range(2):
        async with AsyncSession(engine) as session, session.begin():
            await DispatchJobRepository(session).reject_message(
                stream_key(settings), "1-0", None, "Unknown event type"
            )

    assert len(await load_rejections(engine, settings)) == 1
