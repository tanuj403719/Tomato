"""Tests of the complete dispatch worker, partly in separate processes."""

import asyncio
import logging
import signal
import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import DispatchJob, Order, OutboxEvent, Restaurant
from app.models.enums import OfferStatus
from app.workers.dispatch_worker import run_worker
from app.workers.outbox_publisher import run_publisher
from tests.integration.dispatch import (
    add_job,
    add_ready_order,
    age_pending,
    load_job,
    load_offers,
    load_order,
    load_pending,
    make_consumer,
    make_dispatcher,
    make_due,
    send_message,
)
from tests.integration.network import open_proxy
from tests.integration.order_api import create_actors, order_body, place_order
from tests.integration.outbox import stream_key
from tests.integration.rider_locations import add_riders
from tests.integration.workers import (
    breakable_redis,
    start_worker_process,
    through_proxy,
    wait_until,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_jobs")]

WORKER = "app.workers.dispatch_worker"


# Shortens every time limit.
@pytest.fixture
def fast_settings(settings: Settings) -> Settings:
    """Return settings with which outages take only a few seconds.

    Args:
        settings: Settings with the test database and Redis prefix.
    """
    return settings.model_copy(
        update={
            "outbox_poll_interval_seconds": 0.05,
            "dispatch_scheduler_poll_interval_seconds": 0.05,
            "dispatch_retry_base_seconds": 0.05,
            "dispatch_retry_max_seconds": 0.2,
            "dispatch_no_rider_retry_seconds": 0.2,
            "dispatch_operation_timeout_seconds": 1,
            "db_command_timeout_seconds": 1,
            "dispatch_claim_lease_seconds": 4,
            "dispatch_pending_idle_timeout_seconds": 3,
            "dispatch_stream_block_ms": 200,
        }
    )


# --- The whole way ---


# Checks everything that happens after a restaurant says READY.
async def test_ready_order_is_offered_to_riders_in_turn(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    fast_settings: Settings,
    stop: asyncio.Event,
) -> None:
    """Publisher and dispatch worker run; the riders only send locations."""
    # Events of other tests would only slow this one down.
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None), OutboxEvent.rejected_at.is_(None)
            )
            .values(published_at=func.now(), claim_token=None)
        )
    [customer] = await create_actors(client, "customers")
    [restaurant] = await create_actors(client, "restaurants")
    riders = await create_actors(client, "riders", 2)
    for rider, lat in zip(riders, (28.611, 28.62), strict=True):
        response = await client.post(
            f"/api/riders/{rider.id}/location",
            json={"lat": lat, "lng": 77.03},
            headers=rider.headers,
        )
        assert response.status_code == 200
    # The evaluator API moves new restaurants a little; here it must not.
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Restaurant)
            .where(Restaurant.id == uuid.UUID(restaurant.id))
            .values(latitude=28.61, longitude=77.03)
        )
    created = (await place_order(client, customer, order_body(restaurant))).json()
    order_id = uuid.UUID(created["id"])
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id == order_id)
            .values(payment_status="SUCCEEDED", paid_at=func.now())
        )
    short = fast_settings.model_copy(update={"dispatch_offer_ttl_seconds": 1})
    seen: dict[str, dict] = {}

    # Tells whether both riders have seen an offer.
    async def have_both_seen_it() -> bool:
        """Request the offers of both riders and remember them."""
        for rider in riders:
            response = await client.get(
                f"/api/riders/{rider.id}/offers", headers=rider.headers
            )
            for offer in response.json():
                seen.setdefault(rider.id, offer)
        return len(seen) == 2

    workers = [
        asyncio.create_task(run_publisher(short, stop)),
        asyncio.create_task(run_worker(short, stop)),
    ]
    try:
        for status in ("ACCEPTED", "READY"):
            response = await client.post(
                f"/api/orders/{order_id}/status",
                json={"status": status},
                headers=restaurant.headers,
            )
            assert response.status_code == 200
        await wait_until(have_both_seen_it)
    finally:
        stop.set()
        async with asyncio.timeout(5):
            await asyncio.gather(*workers)

    assert list(seen) == [rider.id for rider in riders]  # The nearer one first.
    assert {offer["order_id"] for offer in seen.values()} == {str(order_id)}
    first, second = (await load_offers(engine, order_id))[:2]
    assert first.status is OfferStatus.EXPIRED
    assert first.expires_at - first.offered_at == timedelta(seconds=1)
    # Never two questions at once.
    assert second.offered_at >= first.expires_at
    order = await load_order(engine, order_id)
    assert (order.current_status, order.rider_id) == ("READY", None)


# Checks that waiting for messages does not delay offers.
async def test_loops_do_not_wait_for_each_other(
    engine: AsyncEngine, redis: Redis, fast_settings: Settings, stop: asyncio.Event
) -> None:
    """While one loop waits in Redis for seconds, the other creates offers."""
    slow = fast_settings.model_copy(
        update={"dispatch_stream_block_ms": 4000, "redis_timeout_seconds": 6}
    )
    await add_riders(engine, redis, slow, [1])
    worker = asyncio.create_task(run_worker(slow, stop))
    try:
        await asyncio.sleep(0.5)
        order_id = await add_job(engine)
        async with asyncio.timeout(2):
            while not await load_offers(engine, order_id):
                await asyncio.sleep(0.02)
    finally:
        stop.set()
        async with asyncio.timeout(6):
            await worker


# --- Outages ---


# Checks that a worker survives both databases going away.
@pytest.mark.parametrize("server", ["postgres", "redis"])
async def test_worker_survives_an_outage(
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
    await add_riders(engine, redis, fast_settings, [1])

    # Counts the reported failures.
    async def has_noticed() -> bool:
        """Return whether the worker has reported at least three failures."""
        return caplog.messages.count(f"{name} unavailable, pausing") >= 3

    async with open_proxy(address.host or "127.0.0.1", address.port or 6379) as proxy:
        await proxy.stop()
        settings = fast_settings.model_copy(
            update={field: through_proxy(real_url, proxy.port)}
        )
        with caplog.at_level(logging.INFO, logger="app"):
            worker = asyncio.create_task(run_worker(settings, stop))
            for _ in range(2):
                caplog.clear()
                message = await add_ready_order(engine)
                await send_message(redis, settings, message)

                # Tells whether the order was offered.
                async def is_offered(order_id: uuid.UUID = message.order_id) -> bool:
                    """Return whether an offer exists.

                    Args:
                        order_id: Order of this round.
                    """
                    return bool(await load_offers(engine, order_id))

                await wait_until(has_noticed)
                assert not worker.done()
                await proxy.start()
                await wait_until(is_offered)
                assert proxy.connections > 0
                await proxy.stop()
            stop.set()
            async with asyncio.timeout(8):
                await worker

    assert caplog.messages[-1] == "Dispatch worker stopped"


# Checks servers that are reachable but silent.
@pytest.mark.parametrize("server", ["postgres", "redis"])
async def test_frozen_server_is_noticed(
    fast_settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
    server: str,
) -> None:
    """The time limit ends the wait, and the worker can still be stopped."""
    field = "database_url" if server == "postgres" else "redis_url"
    real_url = getattr(fast_settings, field)
    address = make_url(real_url.get_secret_value())
    name = "PostgreSQL" if server == "postgres" else "Redis"

    # Looks for the reported failure.
    async def has_noticed() -> bool:
        """Return whether the worker has reported the outage."""
        return f"{name} unavailable, pausing" in caplog.messages

    async with open_proxy(address.host or "127.0.0.1", address.port or 5432) as proxy:
        settings = fast_settings.model_copy(
            update={field: through_proxy(real_url, proxy.port)}
        )
        worker = asyncio.create_task(run_worker(settings, stop))

        # Tells whether the worker has begun.
        async def is_connected() -> bool:
            """Return whether the worker is using the proxy."""
            return proxy.connections > 0

        await wait_until(is_connected)
        await asyncio.sleep(0.3)
        proxy.freeze()
        await wait_until(has_noticed)
        stop.set()
        async with asyncio.timeout(10):
            await worker


# --- Processes ---


# Checks separate processes and their orderly end.
async def test_worker_processes_share_the_work_and_stop_cleanly(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Three processes make one offer for each of 15 orders and exit with 0."""
    messages = [await add_ready_order(engine) for _ in range(15)]
    for message in messages:
        # Every message arrives twice.
        await send_message(redis, settings, message)
        await send_message(redis, settings, message)
    await add_riders(engine, redis, settings, [1])
    processes = [
        await start_worker_process(
            WORKER,
            settings,
            DISPATCH_STREAM_READ_COUNT="3",
            DISPATCH_JOB_BATCH_SIZE="2",
            DISPATCH_STREAM_BLOCK_MS="500",
        )
        for _ in range(3)
    ]

    # Tells whether all orders were offered.
    async def is_done() -> bool:
        """Return whether every job has had its first round."""
        async with AsyncSession(engine) as session:
            offered = await session.scalar(
                select(func.count())
                .select_from(DispatchJob)
                .where(
                    DispatchJob.offer_round == 1,
                    DispatchJob.order_id.in_([m.order_id for m in messages]),
                )
            )
        return offered == len(messages)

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
        async with asyncio.timeout(8):
            outputs = [(await process.communicate())[1] for process in processes]
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
                await process.wait()

    assert [process.returncode for process in processes] == [0, 0, 0]
    for message in messages:
        assert len(await load_offers(engine, message.order_id)) == 1
    assert await load_pending(redis, settings) == {}
    for first_line, output in zip(first_lines, outputs, strict=True):
        assert b"Dispatch worker started" in first_line
        assert b"Dispatch worker stopped" in output
        assert b"Traceback" not in output
        for url in (settings.database_url, settings.redis_url):
            password = make_url(url.get_secret_value()).password
            assert password and password.encode() not in first_line + output


# Checks a real crash while a rider is being searched.
async def test_killed_scheduler_is_replaced(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """SIGKILL during the search leaves a claim that another worker recovers."""
    order_id = await add_job(engine)
    [rider] = await add_riders(engine, redis, settings, [1])

    # Tells whether a worker owns the job.
    async def is_claimed() -> bool:
        """Return whether the job has a claim token."""
        return (await load_job(engine, order_id)).claim_token is not None

    async with breakable_redis(settings) as (proxy, _):
        proxy.freeze()  # The worker will hang in the search.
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
    assert await load_offers(engine, order_id) == []
    await make_due(engine, order_id)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)
    assert [o.rider_id for o in await load_offers(engine, order_id)] == [rider]


# Checks a real crash while a message is being handled.
async def test_killed_consumer_is_replaced(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """SIGKILL before the commit leaves a pending message for another worker."""
    message = await add_ready_order(engine)
    entry_id = await send_message(redis, settings, message)
    # Exists before the process does, so its pending messages can be read.
    await redis.xgroup_create(
        stream_key(settings), settings.dispatch_consumer_group, id="0"
    )

    # Tells whether the process has received the message.
    async def is_pending() -> bool:
        """Return whether the message waits for a confirmation."""
        return entry_id in await load_pending(redis, settings)

    async with AsyncSession(engine) as session, session.begin():
        # The worker has to wait for this lock and cannot commit.
        await session.get_one(Order, message.order_id, with_for_update=True)
        process = await start_worker_process(WORKER, settings)
        try:
            await wait_until(is_pending)
        finally:
            process.kill()
            await process.wait()

    assert process.returncode == -signal.SIGKILL
    assert await load_job(engine, message.order_id) is None
    await age_pending(redis, settings)
    await make_consumer(engine, redis, settings, "healthy").consume(stop)
    assert await load_job(engine, message.order_id) is not None
    assert await load_pending(redis, settings) == {}


# --- Quiet times ---


# Checks a worker without work.
async def test_idle_worker_is_quiet_and_closes_its_connections(
    fast_settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Many empty rounds leave no log line, and all connections are closed."""
    url = make_url(fast_settings.redis_url.get_secret_value())
    async with open_proxy(url.host or "127.0.0.1", url.port or 6379) as proxy:
        settings = fast_settings.model_copy(
            update={"redis_url": through_proxy(fast_settings.redis_url, proxy.port)}
        )
        with caplog.at_level(logging.INFO, logger="app"):
            worker = asyncio.create_task(run_worker(settings, stop))
            await asyncio.sleep(0.7)
            assert proxy.connections > 0
            stop.set()
            async with asyncio.timeout(1):
                await worker

        # Tells whether every connection was closed.
        async def is_disconnected() -> bool:
            """Return whether the worker has left the proxy."""
            return proxy.connections == 0

        await wait_until(is_disconnected)

    assert caplog.messages == [
        "Dispatch worker started",
        "Consumer group ready",
        "Dispatch worker stopped",
    ]
