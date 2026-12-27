"""Tests of publishing outbox events, with real PostgreSQL and Redis."""

import asyncio
import logging
import signal
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import Order, OutboxEvent
from app.repositories.outbox import OutboxRepository
from app.repositories.redis_streams import DispatchStreamRepository
from app.schemas.dispatch import DispatchMessage
from app.services.outbox_publisher import BatchResult
from app.workers.outbox_publisher import run_publisher
from tests.integration.database import wait_until_blocked
from tests.integration.network import open_proxy
from tests.integration.order_api import create_actors, order_body, place_order
from tests.integration.outbox import (
    add_events,
    load_event,
    make_available,
    make_publisher,
    read_event_ids,
    read_stream,
    seconds_until_available,
    stream_key,
)
from tests.integration.workers import (
    breakable_redis,
    start_worker_process,
    through_proxy,
    wait_until,
)

pytestmark = pytest.mark.integration

LEASE = timedelta(seconds=30)
WORKER = "app.workers.outbox_publisher"


# Keeps events of other tests from being published here.
@pytest.fixture(autouse=True)
async def empty_outbox(engine: AsyncEngine) -> None:
    """Finish all events that earlier tests left in the temporary database.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None), OutboxEvent.rejected_at.is_(None)
            )
            .values(published_at=func.now(), claim_token=None)
        )


# Shortens every time limit.
@pytest.fixture
def fast_settings(settings: Settings) -> Settings:
    """Return settings with which outages take fractions of a second.

    Args:
        settings: Settings with the test database and Redis prefix.
    """
    return settings.model_copy(
        update={
            "outbox_poll_interval_seconds": 0.05,
            "outbox_retry_base_seconds": 0.05,
            "outbox_retry_max_seconds": 0.2,
            # Not shorter: a busy computer needs time for ordinary transactions.
            "outbox_operation_timeout_seconds": 1,
            "db_command_timeout_seconds": 1,
            "outbox_claim_lease_seconds": 3,
        }
    )


# --- Successful publishing ---


# Checks the way from the restaurant's request to the stream.
async def test_ready_order_reaches_the_stream(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """One complete message arrives, once, and the order is not changed."""
    [customer] = await create_actors(client, "customers")
    [restaurant] = await create_actors(client, "restaurants")
    created = (await place_order(client, customer, order_body(restaurant))).json()
    order_id = uuid.UUID(created["id"])
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id == order_id)
            .values(payment_status="SUCCEEDED", paid_at=func.now())
        )
    for status in ("ACCEPTED", "READY"):
        response = await client.post(
            f"/api/orders/{order_id}/status",
            json={"status": status},
            headers=restaurant.headers,
        )
    order_before = response.json()
    async with AsyncSession(engine) as session:
        event = await session.scalar(
            select(OutboxEvent).where(OutboxEvent.order_id == order_id)
        )
    publisher = make_publisher(engine, redis, settings)

    assert await publisher.publish_batch(stop) == BatchResult(claimed=1)
    # Without this, the time of the claim alone would keep the event away.
    await make_available(engine, event.id)
    assert await publisher.publish_batch(stop) == BatchResult(claimed=0)

    [(entry_id, fields)] = await read_stream(redis, settings)
    assert fields.keys() == {
        "event_id", "event_type", "order_id", "restaurant_id", "created_at",
        "schema_version",
    }  # fmt: skip
    assert DispatchMessage.model_validate(fields) == DispatchMessage(
        event_id=event.id,
        event_type="ORDER_READY_FOR_DISPATCH",
        order_id=order_id,
        restaurant_id=uuid.UUID(restaurant.id),
        created_at=event.created_at,
    )
    # Redis has its own ID for the entry.
    assert entry_id != str(event.id)

    saved = await load_event(engine, event.id)
    assert saved.published_at is not None
    assert (saved.attempt_count, saved.claim_token, saved.last_error) == (1, None, None)
    order_after = await client.get(
        f"/api/orders/{order_id}", headers=restaurant.headers
    )
    assert order_after.json() == order_before
    assert order_before["dispatch_status"] == "NOT_STARTED"


# Checks the size and the order of batches.
async def test_batches_are_bounded_and_oldest_first(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Five events need three passes of at most two."""
    event_ids = await add_events(engine, 5)
    small = settings.model_copy(update={"outbox_batch_size": 2})
    publisher = make_publisher(engine, redis, small)

    results = [await publisher.publish_batch(stop) for _ in range(4)]

    assert [result.claimed for result in results] == [2, 2, 1, 0]
    assert await read_event_ids(redis, settings) == event_ids


# Checks what is saved while Redis is still working.
async def test_nothing_is_locked_or_published_during_xadd(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """During XADD, the claim is committed, unlocked and not yet published."""
    [event_id] = await add_events(engine)
    real_add = DispatchStreamRepository.add
    during: list[tuple[Any, ...]] = []

    # Looks at the event from another connection, then sends it.
    async def inspect_and_add(
        repository: DispatchStreamRepository, message: DispatchMessage
    ) -> str:
        """Record the state of the event at this moment.

        Args:
            repository: Repository that was called.
            message: Message to send.
        """
        async with AsyncSession(engine) as session:
            # NOWAIT raises an error if anyone holds a lock on the row.
            row = await session.get_one(
                OutboxEvent, event_id, with_for_update={"nowait": True}
            )
            during.append((row.published_at, row.claim_token is not None))
        return await real_add(repository, message)

    monkeypatch.setattr(DispatchStreamRepository, "add", inspect_and_add)

    await make_publisher(engine, redis, settings).publish_batch(stop)

    assert during == [(None, True)]
    assert (await load_event(engine, event_id)).published_at is not None


# Checks why the dispatch worker creates its group with 0.
@pytest.mark.parametrize(("start", "expected"), [("0", 1), ("$", 0)])
async def test_consumer_group_start_decides_about_earlier_messages(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    start: str,
    expected: int,
) -> None:
    """A group created with 0 receives earlier messages; with $ it misses them."""
    await add_events(engine)
    await make_publisher(engine, redis, settings).publish_batch(stop)
    key = stream_key(settings)

    await redis.xgroup_create(key, "dispatch", id=start)
    received = await redis.xreadgroup("dispatch", "worker", {key: ">"})

    assert len(received) == expected


# --- Invalid events ---


# Checks that one broken event does not affect the others.
@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"event_type": "UNKNOWN"}, "Unknown event type"),
        ({"payload": {"order_id": 7}}, "Invalid payload: order_id, restaurant_id"),
    ],
)
async def test_invalid_event_is_set_aside(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    overrides: dict[str, Any],
    reason: str,
) -> None:
    """It is kept with a reason, not tried again, and valid events pass."""
    [invalid_id] = await add_events(engine, **overrides)
    await make_available(engine, invalid_id)
    valid_ids = await add_events(engine, 2)
    publisher = make_publisher(engine, redis, settings)

    assert (await publisher.publish_batch(stop)).claimed == 3
    await make_available(engine, invalid_id)
    assert (await publisher.publish_batch(stop)).claimed == 0

    assert await read_event_ids(redis, settings) == valid_ids
    saved = await load_event(engine, invalid_id)
    assert saved.rejected_at is not None
    assert (saved.published_at, saved.claim_token) == (None, None)
    assert saved.last_error == reason
    [record] = [r for r in caplog.records if r.message == "Event rejected"]
    assert (record.levelname, record.event_id) == ("ERROR", str(invalid_id))


# --- Failures of Redis ---


# Checks an outage and the time after it.
@pytest.mark.parametrize("failure", ["stopped", "frozen"])
async def test_redis_outage_delays_events_but_loses_none(
    engine: AsyncEngine,
    redis: Redis,
    fast_settings: Settings,
    stop: asyncio.Event,
    failure: str,
) -> None:
    """The tried event gets a retry time, the others stay untried."""
    event_ids = await add_events(engine, 3)
    settings = fast_settings.model_copy(
        update={"outbox_retry_base_seconds": 10, "outbox_retry_max_seconds": 60}
    )
    async with breakable_redis(settings) as (proxy, client):
        publisher = make_publisher(engine, client, settings)
        # The connection exists already when the outage begins.
        await client.ping()
        if failure == "stopped":
            await proxy.stop()
        else:
            proxy.freeze()

        async with asyncio.timeout(5):
            result = await publisher.publish_batch(stop)

        assert result == BatchResult(claimed=3, is_redis_available=False)
        tried, *untried = [await load_event(engine, i) for i in event_ids]
        assert (tried.published_at, tried.claim_token) == (None, None)
        assert tried.attempt_count == 1
        assert tried.last_error in ("ConnectionError", "TimeoutError")
        assert 7 < await seconds_until_available(engine, event_ids[0]) <= 10
        for event in untried:
            assert (event.published_at, event.claim_token) == (None, None)
            assert (event.attempt_count, event.last_error) == (0, None)

        # Redis is back, but the first event still has to wait.
        if failure == "stopped":
            await proxy.start()
        else:
            await proxy.stop()  # Drops what the frozen connection held back.
            proxy.unfreeze()
            await proxy.start()
        assert (await publisher.publish_batch(stop)).claimed == 2
        assert await read_event_ids(redis, settings) == event_ids[1:]

        await make_available(engine, event_ids[0])
        assert (await publisher.publish_batch(stop)).claimed == 1

    assert await read_event_ids(redis, settings) == [*event_ids[1:], event_ids[0]]
    recovered = await load_event(engine, event_ids[0])
    assert recovered.published_at is not None
    assert (recovered.attempt_count, recovered.last_error) == (2, None)


# Checks that the number of failures survives a restart.
@pytest.mark.parametrize(("failures", "longest"), [(1, 2), (3, 8), (50, 60)])
async def test_stored_failures_increase_the_delay(
    engine: AsyncEngine,
    settings: Settings,
    stop: asyncio.Event,
    failures: int,
    longest: float,
) -> None:
    """A new publisher continues with the delay that follows, without giving up."""
    [event_id] = await add_events(engine, attempt_count=failures)
    async with breakable_redis(settings) as (proxy, client):
        await proxy.stop()
        await make_publisher(engine, client, settings).publish_batch(stop)

    saved = await load_event(engine, event_id)
    assert (saved.attempt_count, saved.rejected_at) == (failures + 1, None)
    delay = await seconds_until_available(engine, event_id)
    assert longest * 0.7 < delay <= longest


# --- Claims ---


# Claims events the way a publisher does.
async def claim(
    engine: AsyncEngine, limit: int = 20, lease: timedelta = LEASE
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """Claim events and commit, as if the publisher stopped right afterwards.

    Args:
        engine: Engine connected to the test database.
        limit: Most events to claim.
        lease: How long the claim lasts.

    Returns:
        The token and the claimed events.
    """
    token = uuid.uuid4()
    async with AsyncSession(engine) as session, session.begin():
        events = await OutboxRepository(session).claim(token, limit, lease)
    return token, [event.id for event in events]


# Checks that two claims at the same moment share the work.
async def test_running_claim_is_skipped_without_waiting(engine: AsyncEngine) -> None:
    """While one transaction is open, another gets the remaining events."""
    event_ids = await add_events(engine, 4)

    async with AsyncSession(engine) as first:
        first_events = await OutboxRepository(first).claim(uuid.uuid4(), 2, LEASE)
        async with asyncio.timeout(2):
            _, second_ids = await claim(engine)
        await first.commit()

    assert [event.id for event in first_events] == event_ids[:2]
    assert second_ids == event_ids[2:]


# Checks that the lease protects events after the row locks are gone.
async def test_committed_claim_is_respected_until_it_expires(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A publisher that crashed after claiming delays its event, nothing more."""
    [event_id] = await add_events(engine)
    await claim(engine)
    assert 28 < await seconds_until_available(engine, event_id) <= 30
    survivor = make_publisher(engine, redis, settings)

    assert (await survivor.publish_batch(stop)).claimed == 0
    assert await read_event_ids(redis, settings) == []

    await make_available(engine, event_id)
    with caplog.at_level(logging.INFO):
        assert (await survivor.publish_batch(stop)).claimed == 1

    assert await read_event_ids(redis, settings) == [event_id]
    assert "Expired claim recovered" in caplog.messages


# Lists everything a publisher can do at the end of a claim.
FINISHERS = {
    "published": lambda repo, i, t: repo.mark_published(i, t),
    "retry": lambda repo, i, t: repo.schedule_retry(i, t, LEASE, "Error"),
    "rejected": lambda repo, i, t: repo.reject(i, t, "Reason"),
    "released": lambda repo, i, t: repo.release([i], t),
}


# Checks that a slow publisher cannot disturb its successor.
@pytest.mark.parametrize("finish", FINISHERS.values(), ids=FINISHERS.keys())
async def test_former_owner_cannot_change_the_event(
    engine: AsyncEngine, finish: Callable[..., Awaitable[bool | None]]
) -> None:
    """With an outdated token, no result is recorded."""
    [event_id] = await add_events(engine)
    old_token, _ = await claim(engine)
    await make_available(engine, event_id)
    new_token, _ = await claim(engine)
    before = await load_event(engine, event_id)

    async with AsyncSession(engine) as session, session.begin():
        result = await finish(OutboxRepository(session), event_id, old_token)

    assert not result
    after = await load_event(engine, event_id)
    assert after.claim_token == new_token
    for column in OutboxEvent.__table__.columns:
        assert getattr(after, column.key) == getattr(before, column.key)


# Checks a result that is late but still true.
async def test_late_result_counts_if_nobody_took_over(engine: AsyncEngine) -> None:
    """An expired claim without a new owner can still be completed."""
    [event_id] = await add_events(engine)
    token, _ = await claim(engine)
    await make_available(engine, event_id)

    async with AsyncSession(engine) as session, session.begin():
        assert await OutboxRepository(session).mark_published(event_id, token)

    assert (await load_event(engine, event_id)).published_at is not None


# Checks the moment in which an event changes its owner.
async def test_late_result_waits_for_a_running_takeover(engine: AsyncEngine) -> None:
    """The former owner waits for the new claim to commit and then loses."""
    [event_id] = await add_events(engine)
    old_token, _ = await claim(engine)
    await make_available(engine, event_id)

    # Records the result of the former owner.
    async def finish_late() -> bool:
        """Try to mark the event as published with the outdated token."""
        async with AsyncSession(engine) as session, session.begin():
            return await OutboxRepository(session).mark_published(event_id, old_token)

    async with AsyncSession(engine) as successor:
        await OutboxRepository(successor).claim(uuid.uuid4(), 1, LEASE)
        late = asyncio.create_task(finish_late())
        await wait_until_blocked(engine)
        await successor.commit()

    assert await late is False
    assert (await load_event(engine, event_id)).published_at is None


# Checks that nothing is sent when the claim is about to end.
async def test_slow_batch_stops_before_its_claim_expires(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The events that do not fit into the lease are given back untried."""
    event_ids = await add_events(engine, 10)
    real_add = DispatchStreamRepository.add

    # Sends slowly, but within the time limit of one message.
    async def slow_add(
        repository: DispatchStreamRepository, message: DispatchMessage
    ) -> str:
        """Wait before sending.

        Args:
            repository: Repository that was called.
            message: Message to send.
        """
        await asyncio.sleep(0.15)
        return await real_add(repository, message)

    monkeypatch.setattr(DispatchStreamRepository, "add", slow_add)
    short = settings.model_copy(
        update={
            "outbox_operation_timeout_seconds": 0.25,
            "outbox_claim_lease_seconds": 1,
        }
    )

    result = await make_publisher(engine, redis, short).publish_batch(stop)

    assert result == BatchResult(claimed=10)
    published = await read_event_ids(redis, settings)
    assert 1 <= len(published) <= 5
    assert published == event_ids[: len(published)]
    for event_id in event_ids[len(published) :]:
        saved = await load_event(engine, event_id)
        assert (saved.claim_token, saved.attempt_count) == (None, 0)


# Checks many publishers at once.
async def test_simultaneous_publishers_do_not_repeat_events(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Four publishers share 60 events, and each event is sent once."""
    event_ids = await add_events(engine, 60)
    small = settings.model_copy(update={"outbox_batch_size": 5})
    counts = dict.fromkeys(range(4), 0)

    # Publishes until the outbox is empty.
    async def work(number: int) -> None:
        """Run one publisher.

        Args:
            number: Number of the publisher.
        """
        publisher = make_publisher(engine, redis, small, str(number))
        while claimed := (await publisher.publish_batch(stop)).claimed:
            counts[number] += claimed

    await asyncio.gather(*(work(number) for number in counts))

    assert sorted(await read_event_ids(redis, settings)) == sorted(event_ids)
    assert all(count > 0 for count in counts.values())


# --- Crashes and duplicates ---


# Checks the case that makes duplicates unavoidable.
async def test_lost_result_after_xadd_repeats_the_same_event(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Redis gets two entries with different IDs but one event ID.

    Nobody has to wait for the end of the claim, and the other event is not affected.
    """
    event_id, untried_id = await add_events(engine, 2)

    # Stands in for a lost connection to PostgreSQL.
    async def fail(*_arguments: Any) -> bool:
        """Raise an error instead of recording the result.

        Raises:
            ConnectionResetError: Always.
        """
        raise ConnectionResetError

    with monkeypatch.context() as patch:
        patch.setattr(OutboxRepository, "mark_published", fail)
        with pytest.raises(ConnectionResetError):
            await make_publisher(engine, redis, settings).publish_batch(stop)
    assert "Event sent but not recorded, will repeat" in caplog.messages
    for waiting_id in (event_id, untried_id):
        waiting = await load_event(engine, waiting_id)
        assert (waiting.published_at, waiting.claim_token) == (None, None)
        assert await seconds_until_available(engine, waiting_id) <= 0

    await make_publisher(engine, redis, settings).publish_batch(stop)

    [(first_id, first), (second_id, second), (_, other)] = await read_stream(
        redis, settings
    )
    assert other["event_id"] == str(untried_id)
    assert first_id != second_id
    assert first == second
    assert first["event_id"] == str(event_id)
    assert (await load_event(engine, event_id)).published_at is not None


# Checks the other case: Redis is slower than our time limit.
async def test_timeout_does_not_prove_that_redis_got_nothing(
    engine: AsyncEngine, redis: Redis, fast_settings: Settings, stop: asyncio.Event
) -> None:
    """A message that arrives late is repeated, again with the same event ID."""
    [event_id] = await add_events(engine)
    async with breakable_redis(fast_settings) as (proxy, client):
        publisher = make_publisher(engine, client, fast_settings)
        await client.ping()
        proxy.freeze()
        assert not (await publisher.publish_batch(stop)).is_redis_available
        assert await read_event_ids(redis, fast_settings) == []

        # The command was only on its way, and now it arrives.
        proxy.unfreeze()

        # Tells whether the late message is there.
        async def has_arrived() -> bool:
            """Return whether the stream contains a message."""
            return len(await read_event_ids(redis, fast_settings)) == 1

        await wait_until(has_arrived)
        await make_available(engine, event_id)
        # The same client still works and does not mix up old and new replies.
        assert (await publisher.publish_batch(stop)) == BatchResult(claimed=1)

    assert await read_event_ids(redis, fast_settings) == [event_id, event_id]


# Checks a real crash of a real process.
async def test_killed_process_is_replaced(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """SIGKILL during XADD leaves a claim that another publisher recovers."""
    [event_id] = await add_events(engine)

    # Tells whether a publisher owns the event.
    async def is_claimed() -> bool:
        """Return whether the event has a claim token."""
        return (await load_event(engine, event_id)).claim_token is not None

    async with breakable_redis(settings) as (proxy, _):
        proxy.freeze()  # The worker will hang in XADD.
        process = await start_worker_process(
            WORKER,
            settings,
            REDIS_URL=through_proxy(settings.redis_url, proxy.port).get_secret_value(),
        )
        try:
            await wait_until(is_claimed)
        finally:
            process.kill()
            await process.wait()

    assert process.returncode == -signal.SIGKILL
    assert await is_claimed()
    await make_available(engine, event_id)
    await make_publisher(engine, redis, settings).publish_batch(stop)
    assert await read_event_ids(redis, settings) == [event_id]


# --- The worker ---


# Checks separate processes and their orderly end.
async def test_worker_processes_share_the_work_and_stop_cleanly(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Three processes publish 30 events once each and exit with code 0."""
    event_ids = await add_events(engine, 30)
    processes = [
        await start_worker_process(WORKER, settings, OUTBOX_BATCH_SIZE="3")
        for _ in range(3)
    ]

    # Tells whether all events have arrived.
    async def is_done() -> bool:
        """Return whether PostgreSQL has recorded every event as published."""
        async with AsyncSession(engine) as session:
            pending = await session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(
                    OutboxEvent.published_at.is_(None), OutboxEvent.id.in_(event_ids)
                )
            )
        return pending == 0

    try:
        await wait_until(is_done)
        # A worker that starts late must also have installed its signal handlers.
        first_lines = [
            await asyncio.wait_for(process.stderr.readline(), 10)
            for process in processes
        ]
        # Ctrl+C sends SIGINT; Docker and other tools send SIGTERM.
        for process, number in zip(
            processes, (signal.SIGINT, signal.SIGTERM, signal.SIGTERM), strict=True
        ):
            process.send_signal(number)
        async with asyncio.timeout(5):
            outputs = [(await process.communicate())[1] for process in processes]
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
                await process.wait()

    assert [process.returncode for process in processes] == [0, 0, 0]
    assert sorted(await read_event_ids(redis, settings)) == sorted(event_ids)
    for first_line, output in zip(first_lines, outputs, strict=True):
        assert b"Publisher started" in first_line
        assert b"Publisher stopped" in output
        assert b"Traceback" not in output
        for url in (settings.database_url, settings.redis_url):
            password = make_url(url.get_secret_value()).password
            assert password and password.encode() not in first_line + output


# Checks that a worker survives both databases going away.
@pytest.mark.parametrize("server", ["postgres", "redis"])
async def test_worker_survives_an_outage_and_closes_its_connections(
    engine: AsyncEngine,
    redis: Redis,
    fast_settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    server: str,
) -> None:
    """It starts during an outage, recovers, survives a second one, and ends."""
    field = "database_url" if server == "postgres" else "redis_url"
    real_url = getattr(fast_settings, field)
    address = make_url(real_url.get_secret_value())
    name = "PostgreSQL" if server == "postgres" else "Redis"

    # Counts the reported failures.
    async def has_noticed() -> bool:
        """Return whether the worker has reported at least two failures."""
        return caplog.messages.count(f"{name} unavailable, pausing") >= 2

    async with open_proxy(address.host or "127.0.0.1", address.port or 6379) as proxy:
        await proxy.stop()
        settings = fast_settings.model_copy(
            update={field: through_proxy(real_url, proxy.port)}
        )
        expected = []
        with caplog.at_level(logging.INFO):
            worker = asyncio.create_task(run_publisher(settings, stop))
            for _ in range(2):
                caplog.clear()
                expected += await add_events(engine)

                # Tells whether the new event has arrived.
                async def has_arrived(count: int = len(expected)) -> bool:
                    """Return whether enough messages are in the stream.

                    Args:
                        count: Expected number of messages.
                    """
                    return len(await read_event_ids(redis, settings)) >= count

                await wait_until(has_noticed)
                assert not worker.done()
                await proxy.start()
                await wait_until(has_arrived)
                assert proxy.connections > 0
                await proxy.stop()
            await proxy.start()
            await add_events(engine)
            await wait_until(lambda: has_arrived(3))
            stop.set()
            async with asyncio.timeout(3):
                await worker

            # Tells whether every connection was closed.
            async def is_disconnected() -> bool:
                """Return whether the worker has left the proxy."""
                return proxy.connections == 0

            await wait_until(is_disconnected)

    assert set(expected) <= set(await read_event_ids(redis, settings))
    assert caplog.messages[-1] == "Publisher stopped"


# Checks that a frozen PostgreSQL cannot block the worker.
async def test_frozen_postgres_is_noticed(
    fast_settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The time limit ends the query, and the worker can still be stopped."""
    address = make_url(fast_settings.database_url.get_secret_value())

    # Looks for the reported failure.
    async def has_noticed() -> bool:
        """Return whether the worker has reported the outage."""
        return "PostgreSQL unavailable, pausing" in caplog.messages

    async with open_proxy(address.host or "127.0.0.1", address.port or 5432) as proxy:
        url = through_proxy(fast_settings.database_url, proxy.port)
        settings = fast_settings.model_copy(update={"database_url": url})
        worker = asyncio.create_task(run_publisher(settings, stop))

        # Tells whether the worker has begun.
        async def is_connected() -> bool:
            """Return whether the worker is using the proxy."""
            return proxy.connections > 0

        await wait_until(is_connected)
        await asyncio.sleep(0.2)
        proxy.freeze()
        await wait_until(has_noticed)
        stop.set()
        async with asyncio.timeout(8):
            await worker


# Checks an outbox without work.
async def test_empty_outbox_is_polled_quietly(
    engine: AsyncEngine,
    redis: Redis,
    fast_settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Several empty passes leave no log line, and stopping is immediate."""
    with caplog.at_level(logging.INFO, logger="app"):
        worker = asyncio.create_task(run_publisher(fast_settings, stop))
        await asyncio.sleep(0.5)
        stop.set()
        async with asyncio.timeout(1):
            await worker

    assert caplog.messages == ["Publisher started", "Publisher stopped"]
    assert await read_stream(redis, fast_settings) == []


# Checks a stop request in the middle of a batch.
async def test_stopping_finishes_only_the_current_event(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The event being sent is completed, and the others are given back."""
    event_ids = await add_events(engine, 3)
    real_add = DispatchStreamRepository.add

    # Requests the stop while a message is being sent.
    async def stop_and_add(
        repository: DispatchStreamRepository, message: DispatchMessage
    ) -> str:
        """Set the flag, then send.

        Args:
            repository: Repository that was called.
            message: Message to send.
        """
        stop.set()
        return await real_add(repository, message)

    monkeypatch.setattr(DispatchStreamRepository, "add", stop_and_add)

    await run_publisher(settings, stop)

    assert await read_event_ids(redis, settings) == event_ids[:1]
    assert (await load_event(engine, event_ids[0])).published_at is not None
    # Another publisher can continue at once instead of waiting for the lease. The
    # events were given back at the same moment, so their sequence is random.
    _, claimed = await claim(engine)
    assert set(claimed) == set(event_ids[1:])


# --- Database load ---


# Checks that old events do not slow down the search for new ones.
async def test_claiming_uses_the_index_of_pending_events(engine: AsyncEngine) -> None:
    """Among 5,000 published events, only the small index is read."""
    [event_id] = await add_events(engine)
    statements: list[tuple[str, Any]] = []

    # Remembers the SQL that the repository really sends.
    def remember(_connection, _cursor, statement, parameters, *_rest) -> None:
        """Store a statement with its parameters."""
        statements.append((statement, parameters))

    async with engine.connect() as connection:
        await connection.execute(
            text(
                "INSERT INTO outbox_events (id, order_id, event_type, payload, "
                "published_at) SELECT gen_random_uuid(), order_id, event_type, "
                "payload, now() FROM outbox_events, generate_series(1, 5000) "
                "WHERE id = :id"
            ),
            {"id": event_id},
        )
        await connection.execute(text("ANALYZE outbox_events"))
        sqlalchemy_event.listen(engine.sync_engine, "before_cursor_execute", remember)
        try:
            async with AsyncSession(bind=connection) as session:
                await OutboxRepository(session).claim(uuid.uuid4(), 20, LEASE)
                statement, parameters = statements[0]
                explained = await (await session.connection()).exec_driver_sql(
                    f"EXPLAIN {statement}", parameters
                )
                plan = "\n".join(explained.scalars())
        finally:
            sqlalchemy_event.remove(
                engine.sync_engine, "before_cursor_execute", remember
            )
        # Nothing of this is kept.
        await connection.rollback()

    assert "ix_outbox_events_available_at_pending" in plan
    assert "Seq Scan" not in plan
