"""Tests of live tracking when something goes wrong, and of its use of resources."""

import asyncio
import signal
import socket
import time
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from httpx import AsyncClient, ConnectError
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.models.enums import OrderStatus
from app.repositories.rider_locations import RiderLocationRepository, RiderPosition
from app.schemas.tracking import TrackingState
from tests.integration.acceptance import locked
from tests.integration.dispatch import load_order
from tests.integration.network import TcpProxy, open_proxy
from tests.integration.order_api import make_actor
from tests.integration.rider_locations import age_rider, place_rider
from tests.integration.tracking import (
    LiveServer,
    add_assigned_order,
    add_order,
    change_silently,
    follow,
    is_idle,
    ping,
    serve,
    set_status,
    track_path,
    wait_until_listening,
)
from tests.integration.workers import start_worker_process, through_proxy, wait_until

pytestmark = pytest.mark.integration


# Makes the regular refresh frequent and the limits short.
@pytest.fixture
def fast_settings(settings: Settings) -> Settings:
    """Return settings with which outages are noticed and repaired quickly.

    Args:
        settings: Settings with the test database and Redis prefix.
    """
    return settings.model_copy(
        update={
            "tracking_refresh_interval_seconds": 0.5,
            "tracking_operation_timeout_seconds": 1,
            "db_command_timeout_seconds": 1,
            "redis_timeout_seconds": 1,
        }
    )


# Provides a server that repairs problems quickly.
@pytest.fixture
async def server(fast_settings: Settings) -> AsyncIterator[LiveServer]:
    """Yield a server and check afterwards that nothing is left over.

    Args:
        fast_settings: Settings with short times.
    """
    async with serve(fast_settings) as live_server:
        yield live_server
        assert is_idle(live_server.gateway)


# Provides a server whose connection to one database can be broken.
@pytest.fixture
async def proxied(
    request: pytest.FixtureRequest, fast_settings: Settings
) -> AsyncIterator[tuple[LiveServer, TcpProxy]]:
    """Yield a server and the proxy between it and PostgreSQL or Redis.

    The real servers and everyone else who uses them are not affected.

    Args:
        request: Contains the name of the setting with the address.
        fast_settings: Settings with short times.
    """
    real_url = getattr(fast_settings, request.param)
    address = make_url(real_url.get_secret_value())
    async with open_proxy(address.host or "127.0.0.1", address.port or 6379) as proxy:
        broken = fast_settings.model_copy(
            update={request.param: through_proxy(real_url, proxy.port)}
        )
        async with serve(broken) as live_server:
            yield live_server, proxy
            assert is_idle(live_server.gateway)


# --- Lost notifications ---


# Checks the repair of everything that nobody announced.
async def test_refresh_finds_what_no_notification_told(
    server: LiveServer, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """A lost notification delays an update, but it is not lost."""
    order_id, customer, rider = await add_assigned_order(engine)

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await change_silently(engine, order_id, current_status=OrderStatus.PICKED_UP)
        assert (await stream.next("tracking_update"))["status"] == "PICKED_UP"

        # Going offline is the end of messages, so nothing can announce it.
        rider_id = uuid.UUID(rider.id)
        await place_rider(redis, settings, rider_id, 1)
        online = await stream.next("tracking_update")
        assert online["rider_online"] is True
        await age_rider(redis, settings, rider_id, 61)
        offline = await stream.until(rider_online=False)
        assert offline["rider_location"]["lat"] == online["rider_location"]["lat"]
        assert (
            offline["rider_location"]["recorded_at"]
            < online["rider_location"]["recorded_at"]
        )
        await ping(server, rider, 28.7, 77.1)
        assert (await stream.next("tracking_update"))["rider_online"] is True


# Checks that every change is seen, whenever a stream begins.
async def test_no_change_is_missed_while_a_stream_opens(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Changes between the snapshot and the subscription are found.

    The regular refresh is switched off, so it cannot hide a gap.
    """
    slow = settings.model_copy(update={"tracking_refresh_interval_seconds": 600})
    orders = [await add_assigned_order(engine) for _ in range(12)]
    async with serve(slow) as server:
        # Changes an order at a certain moment after its stream was requested.
        async def open_and_change(number: int) -> None:
            """Follow an order whose status changes meanwhile.

            Args:
                number: Number of the order, which decides about the moment.
            """
            order_id, customer, rider = orders[number]

            # Moves the order forward.
            async def change() -> None:
                """Wait for the chosen moment and pick the order up."""
                await asyncio.sleep(number * 0.04)
                await set_status(server, rider, order_id, "PICKED_UP")

            changing = asyncio.create_task(change())
            async with follow(server, customer, order_id) as stream:
                await stream.until(status="PICKED_UP")
            await changing

        await asyncio.gather(*(open_and_change(number) for number in range(12)))


# Checks that a customer who comes back sees everything.
async def test_reconnecting_customer_gets_a_new_snapshot(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """Nothing is replayed. The new snapshot contains the result."""
    order_id, customer, rider = await add_assigned_order(engine)

    async with follow(server, customer, order_id) as stream:
        assert (await stream.next("snapshot"))["status"] == "READY"
    await set_status(server, rider, order_id, "PICKED_UP")
    await ping(server, rider, 28.7, 77.1)
    async with follow(server, customer, order_id) as stream:
        snapshot = await stream.next("snapshot")

    assert snapshot["status"] == "PICKED_UP"
    assert snapshot["rider_location"]["lat"] == pytest.approx(28.7, abs=0.00001)


# Checks that nobody hears about changes that may be undone.
async def test_uncommitted_change_is_not_shown(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """A change that is rolled back never reaches a customer."""
    order_id, customer = await add_order(engine)

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        async with AsyncSession(engine) as session:
            await session.execute(
                text(
                    "UPDATE orders SET payment_status = 'SUCCEEDED', paid_at = now() "
                    "WHERE id = :id"
                ),
                {"id": order_id},
            )
            # Longer than two regular refreshes.
            await stream.expect_silence(1.2)
            await session.rollback()
        await stream.expect_silence(0.7)


# Checks the promise that a customer never sees where the rider goes afterwards.
async def test_position_after_the_delivery_is_never_shown(
    server: LiveServer, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order is delivered while the gateway is reading.

    The gateway gets the newest position, but it checks the order only afterwards. The
    other way round, it would believe that the order is still on its way.
    """
    order_id, customer, rider = await add_assigned_order(engine)
    await set_status(server, rider, order_id, "PICKED_UP")
    await ping(server, rider, 28.7, 77.1)
    original = server.gateway._locations.find_many

    # Delivers the order at the worst moment.
    async def deliver_and_find(
        rider_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, RiderPosition]:
        """Finish the delivery, ride on, and only then read the position.

        Args:
            rider_ids: Riders to look up.
        """
        monkeypatch.setattr(server.gateway._locations, "find_many", original)
        await set_status(server, rider, order_id, "DELIVERED")
        await ping(server, rider, 28.9, 77.3)
        return await original(rider_ids)

    async with follow(server, customer, order_id) as stream:
        snapshot = await stream.next("snapshot")
        assert snapshot["rider_location"]["lat"] == pytest.approx(28.7, abs=0.00001)
        monkeypatch.setattr(server.gateway._locations, "find_many", deliver_and_find)
        final = await stream.next("completed")
        assert final["status"] == "DELIVERED"
        assert final["rider_location"] is None
        await stream.expect_end()


# --- Outages ---


# Checks tracking without Redis.
@pytest.mark.parametrize("proxied", ["redis_url"], indirect=True)
async def test_redis_outage_hides_only_the_position(
    proxied: tuple[LiveServer, TcpProxy], engine: AsyncEngine
) -> None:
    """The status still works, and notifications return with Redis."""
    server, proxy = proxied
    order_id, customer, rider = await add_assigned_order(engine)
    await ping(server, rider, 28.7, 77.1)

    async with follow(server, customer, order_id) as stream:
        assert (await stream.next("snapshot"))["rider_online"] is True
        await wait_until_listening(server, order_id)
        await proxy.stop()
        unknown = await stream.next("tracking_update")
        assert unknown["rider_online"] is None
        assert unknown["rider_location"] is None

        # The change is saved, although it cannot be announced.
        started_at = time.monotonic()
        await set_status(server, rider, order_id, "PICKED_UP")
        assert time.monotonic() - started_at < 1.5
        await stream.until(status="PICKED_UP")

        await proxy.start()
        await stream.until(rider_online=True)
        await wait_until_listening(server, order_id)


# Checks that the listener works again, not only the timer.
@pytest.mark.parametrize("failure", ["cut", "frozen"])
async def test_listener_reconnects(
    settings: Settings,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    """After an outage, all channels are subscribed again without any help.

    Args:
        settings: Settings with the test database and Redis prefix.
        engine: Engine connected to the test database.
        monkeypatch: Pytest helper that undoes changes.
        failure: How the connection fails.
    """
    monkeypatch.setattr("app.repositories.tracking_pubsub._PING_SECONDS", 0.4)
    address = make_url(settings.redis_url.get_secret_value())
    order_id, customer, rider = await add_assigned_order(engine)
    async with open_proxy(address.host or "127.0.0.1", address.port or 6379) as proxy:
        broken = settings.model_copy(
            update={
                "redis_url": through_proxy(settings.redis_url, proxy.port),
                "redis_timeout_seconds": 1,
                # Without the timer, only notifications can cause updates.
                "tracking_refresh_interval_seconds": 600,
            }
        )
        async with (
            serve(settings) as healthy,
            serve(broken) as server,
            follow(server, customer, order_id) as stream,
        ):
            await stream.next("snapshot")
            await wait_until_listening(server, order_id)
            if failure == "cut":
                await proxy.stop()
            else:
                proxy.freeze()
            await asyncio.sleep(1)
            # Another process announces this, and our listener cannot hear it.
            await set_status(healthy, rider, order_id, "PICKED_UP")
            await asyncio.sleep(0.5)
            if failure == "cut":
                await proxy.start()
            else:
                # A frozen connection never comes back: only a new one helps.
                await proxy.stop()
                proxy.unfreeze()
                await proxy.start()
            await stream.until(status="PICKED_UP")
            await wait_until_listening(server, order_id)
            await ping(healthy, rider, 28.7, 77.1)
            await stream.until(rider_online=True)


# Checks tracking without PostgreSQL.
@pytest.mark.parametrize("failure", ["cut", "frozen"])
@pytest.mark.parametrize("proxied", ["database_url"], indirect=True)
async def test_postgres_outage_is_reported_once(
    proxied: tuple[LiveServer, TcpProxy], engine: AsyncEngine, failure: str
) -> None:
    """Open streams wait, new ones are refused, and both work again later."""
    server, proxy = proxied
    order_id, customer = await add_order(engine)

    async with follow(server, customer, order_id) as stream:
        before = await stream.next("snapshot")
        if failure == "cut":
            await proxy.stop()
        else:
            proxy.freeze()
        problem = await stream.next("tracking_unavailable")
        assert problem == {"detail": "Tracking is temporarily unavailable"}

        refused = await server.client.get(
            track_path(order_id), headers=customer.headers
        )
        assert refused.status_code == 503
        assert set(refused.json()) == {"detail"}
        # Several attempts have failed by now, but the client was told only once.
        await stream.expect_silence(1.2)

        if failure == "cut":
            await proxy.start()
        else:
            proxy.unfreeze()
        assert await stream.next("tracking_update") == before
    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")


# Checks that a mistake in our code does not stop everything.
async def test_refresher_survives_unexpected_errors(
    server: LiveServer, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error in one round is logged, and the next round works."""
    order_id, customer, _ = await add_assigned_order(engine)

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        with monkeypatch.context() as changes:
            changes.setattr(
                RiderLocationRepository,
                "find_many",
                lambda *_: (_ for _ in ()).throw(ValueError("a mistake")),
            )
            await stream.next("tracking_unavailable")
        await stream.next("tracking_update")


# Checks that locations are stored even if nobody can be told.
async def test_failed_notification_does_not_lose_the_position(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """An error of PUBLISH inside the script has no effect on the rest."""
    user = f"tomato-test-{uuid.uuid4().hex}"
    _, _, rider = await add_assigned_order(engine)
    # This temporary user may do everything except publishing.
    await redis.acl_setuser(
        user,
        enabled=True,
        nopass=True,
        keys=[f"{settings.redis_key_prefix}:*"],
        commands=["+@all", "-publish"],
    )
    try:
        url = make_url(settings.redis_url.get_secret_value()).set(
            username=user, password="any"
        )
        restricted = Redis.from_url(url.render_as_string(hide_password=False))
        repository = RiderLocationRepository(restricted, settings.redis_key_prefix, 60)
        saved_at = await repository.save(
            uuid.UUID(rider.id), 28.7, 77.1, add_unknown=True
        )
        assert saved_at is not None
        assert (await repository.find(uuid.UUID(rider.id))).is_online
        await restricted.aclose()
    finally:
        await redis.acl_deluser(user)


# --- Resources ---


# Checks that a stream does not occupy the database.
async def test_many_streams_share_one_database_connection(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Thirty streams work with a pool of one, and it is free in between."""
    small = settings.model_copy(update={"db_pool_size": 1, "db_max_overflow": 0})
    orders = [await add_assigned_order(engine) for _ in range(30)]
    async with serve(small) as server:
        pool = server.app.state.session_factory.kw["bind"].pool

        # Follows one order from the snapshot to the delivery.
        async def follow_to_the_end(number: int) -> None:
            """Wait for all others, then deliver the order.

            Args:
                number: Number of the order.
            """
            order_id, customer, rider = orders[number]
            async with follow(server, customer, order_id) as stream:
                await stream.next("snapshot")
                await all_open.wait()
                await wait_until_listening(server, order_id)
                assert server.gateway.stream_count == 30
                await all_checked.wait()
                await set_status(server, rider, order_id, "PICKED_UP")
                await set_status(server, rider, order_id, "DELIVERED")
                await stream.until(status="DELIVERED")

        all_open, all_checked = asyncio.Barrier(30), asyncio.Barrier(30)
        await asyncio.gather(*(follow_to_the_end(number) for number in range(30)))
        assert pool.checkedout() == 0

        # The same with an open and silent stream.
        order_id, customer = await add_order(engine)
        async with follow(server, customer, order_id) as stream:
            await stream.next("snapshot")
            await asyncio.sleep(0.6)
            assert pool.checkedout() == 0


# Checks the number of queries.
async def test_many_movements_need_few_queries(
    settings: Settings, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Movements during one round are answered together."""
    order_id, customer, rider = await add_assigned_order(engine)
    async with serve(settings) as server:
        rounds = 0
        original = server.gateway._refresh_orders

        # Counts the rounds.
        async def count(order_ids: set[uuid.UUID]) -> None:
            """Read the orders as usual.

            Args:
                order_ids: Orders to read.
            """
            nonlocal rounds
            rounds += 1
            await original(order_ids)

        async with follow(server, customer, order_id) as stream:
            await stream.next("snapshot")
            await wait_until_listening(server, order_id)
            monkeypatch.setattr(server.gateway, "_refresh_orders", count)
            started_at = time.monotonic()
            for number in range(200):
                await ping(server, rider, 28 + number / 1000, 77)
            last = 28 + 199 / 1000
            async with asyncio.timeout(5):
                while True:
                    update = await stream.next("tracking_update")
                    if abs(update["rider_location"]["lat"] - last) < 0.00001:
                        break
            seconds = time.monotonic() - started_at
    # At most ten rounds per second, and a few for the start and the end.
    assert rounds <= seconds * 10 + 3


# Checks the other side of that limit.
async def test_first_news_after_a_quiet_time_is_read_at_once(
    settings: Settings, engine: AsyncEngine
) -> None:
    """A new stream does not wait for the end of a round that has nothing to gather."""
    order_id, customer = await add_order(engine)
    durations = []
    async with serve(settings) as server:
        for _ in range(8):
            started_at = time.monotonic()
            async with follow(server, customer, order_id) as stream:
                await stream.next("snapshot")
                durations.append(time.monotonic() - started_at)
            await asyncio.sleep(0.2)
    # The best attempt, because the computer may be busy. With a fixed pause of 0.1
    # seconds, even that would take longer.
    assert min(durations) < 0.08


# Checks that disconnects are noticed.
async def test_disconnect_frees_everything(
    server: LiveServer, engine: AsyncEngine, redis: Redis
) -> None:
    """Order, rider, channels and connection are forgotten."""
    order_id, customer, rider = await add_assigned_order(engine)
    prefix = server.app.state.settings.redis_key_prefix
    channels = [f"{prefix}:tracking:order:{order_id}"]
    channels.append(f"{prefix}:tracking:rider:{rider.id}")

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await wait_until_listening(server, order_id)
        assert [count for _, count in await redis.pubsub_numsub(*channels)] == [1, 1]

    # Tells whether all traces are gone.
    async def is_clean() -> bool:
        """Return whether gateway and Redis have forgotten the stream."""
        counts = [count for _, count in await redis.pubsub_numsub(*channels)]
        return is_idle(server.gateway) and counts == [0, 0]

    await wait_until(is_clean)


# Checks clients that stop reading but do not disconnect.
async def test_client_that_does_not_read_is_given_up(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """It holds nobody up, and its place becomes free after the time limit."""
    order_id, customer, rider = await add_assigned_order(engine)
    order = await load_order(engine, order_id)
    port = server.uvicorn.servers[0].sockets[0].getsockname()[1]
    _, lazy = await asyncio.open_connection("127.0.0.1", port, limit=1)
    lazy.write(
        f"GET {track_path(order_id)} HTTP/1.1\r\nHost: test\r\n"
        f"Authorization: Bearer {customer.token}\r\n\r\n".encode()
    )
    await wait_until(lambda: _has_streams(server, 1))
    [mailbox] = server.gateway._orders[order_id].clients

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await wait_until_listening(server, order_id)

        # Fill all buffers between the server and the lazy client.
        number = 0
        async with asyncio.timeout(20):
            while server.gateway.stream_count == 2:
                number += 1
                order.updated_at += timedelta(seconds=1)
                mailbox.put(TrackingState.from_order(order))
                await asyncio.sleep(0 if number % 100 else 0.001)

        # The other customer was not affected.
        await ping(server, rider, 28.7, 77)
        await stream.until(rider_online=True)
    lazy.transport.abort()


# Tells how many streams are open.
async def _has_streams(server: LiveServer, count: int) -> bool:
    """Compare the number of open streams.

    Args:
        server: Server to look at.
        count: Expected number.
    """
    return server.gateway.stream_count == count


# Checks the limit of a process.
async def test_too_many_streams_are_refused(
    settings: Settings, engine: AsyncEngine
) -> None:
    """The place of a stream can be used again after its end."""
    order_id, customer = await add_order(engine)
    limited = settings.model_copy(update={"tracking_max_streams": 1})
    async with serve(limited) as server:
        async with follow(server, customer, order_id) as stream:
            await stream.next("snapshot")
            response = await server.client.get(
                track_path(order_id), headers=customer.headers
            )
            assert response.status_code == 503
        await wait_until(lambda: _has_streams(server, 0))
        async with follow(server, customer, order_id) as stream:
            await stream.next("snapshot")


# Checks that a stream shows signs of life without any database.
async def test_heartbeats_need_no_queries(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Heartbeats arrive although the order was read only at the beginning."""
    quiet = settings.model_copy(
        update={
            "tracking_heartbeat_seconds": 0.1,
            "tracking_refresh_interval_seconds": 600,
        }
    )
    order_id, customer = await add_order(engine)
    async with serve(quiet) as server, follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await wait_until_listening(server, order_id)
        # From now on, every query would fail.
        server.gateway._session_factory = None
        before = stream.heartbeats
        await stream.expect_silence(1)
        assert stream.heartbeats - before >= 5


# Checks that a waiting transaction is not disturbed.
async def test_tracking_does_not_wait_for_locks(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """An order that is being changed can still be followed."""
    order_id, customer = await add_order(engine)
    order = await load_order(engine, order_id)
    async with (
        locked(engine, type(order), order_id),
        follow(server, customer, order_id) as stream,
    ):
        await stream.next("snapshot")


# --- Shutdown ---


# Checks the end of a real process.
async def test_process_stops_although_streams_are_open(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Customers are told to come back, and the process ends quickly."""
    order_id, customer = await add_order(engine)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = await start_worker_process(
        "uvicorn",
        settings,
        UVICORN_APP="app.main:app",
        UVICORN_PORT=str(port),
        JWT_SECRET=settings.jwt_secret.get_secret_value(),
    )
    # Reads the log, so that the process never waits for us.
    log = asyncio.create_task(process.stderr.read())
    try:
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            # Tells whether the process accepts requests.
            async def is_up() -> bool:
                """Return whether the process answers."""
                try:
                    return (await client.get("/health/live")).status_code == 200
                except ConnectError:
                    return False

            await wait_until(is_up)
            path, headers = track_path(order_id), customer.headers
            async with client.stream("GET", path, headers=headers) as response:
                lines = response.aiter_lines()
                assert await anext(lines) == "event: snapshot"
                process.send_signal(signal.SIGTERM)
                started_at = time.monotonic()
                rest = [line async for line in lines]
            assert "event: closed" in rest
            assert 'data: {"reason":"server_shutdown"}' in rest
            async with asyncio.timeout(5):
                await process.wait()
            assert time.monotonic() - started_at < 3
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert "Application stopped" in (await log).decode()


# Checks that a stopping process takes no new customers.
async def test_no_stream_opens_during_the_shutdown(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """The load balancer or the client will choose another process."""
    order_id, _ = await add_order(engine)
    order = await load_order(engine, order_id)
    customer = make_actor(ActorRole.CUSTOMER, str(order.customer_id))
    server.gateway.end_streams()

    response = await server.client.get(track_path(order_id), headers=customer.headers)
    assert response.status_code == 503
