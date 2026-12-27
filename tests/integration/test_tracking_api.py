"""Tests of following an order live, with a real server."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.security import ActorRole
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from tests.integration.acceptance import accept, offer_order
from tests.integration.dispatch import (
    add_ready_order,
    load_order,
    make_consumer,
    make_dispatcher,
    send_message,
)
from tests.integration.factories import make_ready_order
from tests.integration.order_api import make_actor
from tests.integration.rider_locations import add_riders, age_rider, place_rider
from tests.integration.test_payment_webhook import make_event, send
from tests.integration.tracking import (
    LiveServer,
    add_assigned_order,
    add_order,
    follow,
    is_idle,
    ping,
    save_order,
    serve,
    set_status,
    track_path,
    wait_until_listening,
)

pytestmark = pytest.mark.integration


# Compares coordinates.
def near(degrees: float) -> object:
    """Return a value that equals a coordinate after Redis has stored it.

    Redis rounds positions by less than one meter.

    Args:
        degrees: The coordinate that was sent.
    """
    return pytest.approx(degrees, abs=0.00001)


# Makes the regular refresh so rare that only notifications can cause updates.
@pytest.fixture
async def server(settings: Settings) -> AsyncIterator[LiveServer]:
    """Yield a server whose timer never fires during a test.

    Args:
        settings: Settings with the test database and Redis prefix.
    """
    slow = settings.model_copy(update={"tracking_refresh_interval_seconds": 600})
    async with serve(slow) as live_server:
        yield live_server
        assert is_idle(live_server.gateway)


# --- Who may follow ---


# Checks everyone who must not see an order.
async def test_only_the_customer_may_follow(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """All refusals are ordinary responses, sent before any stream starts."""
    order_id, customer, rider = await add_assigned_order(engine)
    order = await load_order(engine, order_id)
    restaurant = make_actor(ActorRole.RESTAURANT, str(order.restaurant_id))
    expired = make_actor(ActorRole.CUSTOMER, customer.id, age=61)
    forged = make_actor(ActorRole.CUSTOMER, customer.id, secret="x" * 40)

    # Asks for the stream of the order.
    async def request(headers: dict[str, str], wanted: uuid.UUID = order_id) -> int:
        """Return the status of the response.

        Args:
            headers: Headers with or without a token.
            wanted: Order in the URL.
        """
        response = await server.client.get(track_path(wanted), headers=headers)
        assert response.headers["content-type"] == "application/json"
        assert set(response.json()) == {"detail"}
        return response.status_code

    assert await request({}) == 401
    assert await request({"Authorization": "Bearer nonsense"}) == 401
    assert await request(expired.headers) == 401
    assert await request(forged.headers) == 401
    assert await request(make_actor().headers) == 403
    # Even the assigned rider and the restaurant: this endpoint is for customers.
    assert await request(rider.headers) == 403
    assert await request(restaurant.headers) == 403
    assert await request(customer.headers, uuid.uuid4()) == 404
    in_query = await server.client.get(
        track_path(order_id), params={"token": customer.token}
    )
    assert in_query.status_code == 401


# Checks that a token is not extended by a stream.
async def test_stream_ends_when_the_token_expires(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """The client is told why, and can come back with a new token."""
    order_id, customer = await add_order(engine)
    old = make_actor(ActorRole.CUSTOMER, customer.id, age=58)

    started_at = time.monotonic()
    async with follow(server, old, order_id) as stream:
        await stream.next("snapshot")
        assert await stream.next("closed") == {"reason": "token_expired"}
        await stream.expect_end()
    assert time.monotonic() - started_at < 3
    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")


# --- The first event ---


# Checks an order without a rider.
async def test_snapshot_before_the_assignment(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """What does not exist yet is null, and nothing private is included."""
    order_id, customer = await add_order(engine)
    order = await load_order(engine, order_id)

    async with follow(server, customer, order_id) as stream:
        headers = stream.response.headers
        assert headers["content-type"].startswith("text/event-stream")
        assert headers["cache-control"] == "no-store"
        snapshot = await stream.next("snapshot")

    assert datetime.fromisoformat(snapshot.pop("updated_at")) == order.updated_at
    assert snapshot == {
        "order_id": str(order_id),
        "status": "PLACED",
        "payment_status": "PENDING",
        "dispatch_status": "NOT_STARTED",
        "rider_id": None,
        "rider_location": None,
        "rider_online": None,
        "cancellation_reason": None,
    }


# Checks what is known about an assigned rider.
@pytest.mark.parametrize("situation", ["online", "offline", "never seen"])
async def test_snapshot_shows_the_rider(
    server: LiveServer,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    situation: str,
) -> None:
    """An old position is shown as old, and a missing one is not invented."""
    order_id, customer, rider = await add_assigned_order(engine)
    rider_id = uuid.UUID(rider.id)
    if situation != "never seen":
        await place_rider(redis, settings, rider_id, 1)
    if situation == "offline":
        await age_rider(redis, settings, rider_id, 61)

    async with follow(server, customer, order_id) as stream:
        snapshot = await stream.next("snapshot")

    assert snapshot["rider_id"] == rider.id
    assert snapshot["rider_online"] is (situation == "online")
    if situation == "never seen":
        assert snapshot["rider_location"] is None
    else:
        location = snapshot["rider_location"]
        assert location["lat"] == pytest.approx(28.619, abs=0.001)
        assert location["lng"] == pytest.approx(77.03, abs=0.001)
        age = time.time() - datetime.fromisoformat(location["recorded_at"]).timestamp()
        assert age == pytest.approx(61 if situation == "offline" else 0, abs=3)


# Checks an order that is over.
async def test_delivered_order_shows_no_position(
    server: LiveServer, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The rider is on the way to someone else by now."""
    order_id, customer, rider = await add_assigned_order(
        engine,
        current_status=OrderStatus.DELIVERED,
        dispatch_status=DispatchStatus.COMPLETED,
    )
    await place_rider(redis, settings, uuid.UUID(rider.id), 1)

    async with follow(server, customer, order_id) as stream:
        snapshot = await stream.next("snapshot")
        assert snapshot["status"] == "DELIVERED"
        assert snapshot["rider_id"] == rider.id
        assert snapshot["rider_location"] is None
        assert snapshot["rider_online"] is None
        assert await stream.next("completed") == snapshot
        await stream.expect_end()


# --- Live updates, caused by notifications only ---


# Checks the last part of a delivery.
async def test_updates_until_the_delivery(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """Positions and status changes arrive in sequence, and then the stream ends."""
    order_id, customer, rider = await add_assigned_order(engine)

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await wait_until_listening(server, order_id)
        for lat in (28.611, 28.612, 28.613):
            await ping(server, rider, lat, 77.031)
            update = await stream.next("tracking_update")
            assert update["rider_location"]["lat"] == near(lat)
            assert update["rider_online"] is True
        await set_status(server, rider, order_id, "PICKED_UP")
        assert (await stream.next("tracking_update"))["status"] == "PICKED_UP"
        await ping(server, rider, 28.62, 77.04)
        update = await stream.next("tracking_update")
        assert update["rider_location"]["lat"] == near(28.62)
        await set_status(server, rider, order_id, "DELIVERED")
        final = await stream.next("completed")
        await stream.expect_end()

    assert final["status"] == "DELIVERED"
    assert final["dispatch_status"] == "COMPLETED"
    assert final["rider_location"] is None


# Checks the way to the assignment.
async def test_assignment_and_first_position_arrive_together(
    server: LiveServer, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """As soon as a rider accepts, the customer sees who it is and where."""
    [rider_id] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider_id])
    order = await load_order(engine, order_id)
    customer = make_actor(ActorRole.CUSTOMER, str(order.customer_id))
    rider = make_actor(ActorRole.RIDER, str(rider_id))

    async with follow(server, customer, order_id) as stream:
        assert (await stream.next("snapshot"))["dispatch_status"] == "OFFER_PENDING"
        await wait_until_listening(server, order_id)
        # Not their rider yet, so nothing may be shown.
        await ping(server, rider, 28.615, 77.03)
        await stream.expect_silence(0.4)
        assert (await accept(server.client, rider_id, offer_id)).status_code == 200
        update = await stream.next("tracking_update")
        assert update["dispatch_status"] == "ASSIGNED"
        assert update["rider_id"] == str(rider_id)
        assert update["rider_location"]["lat"] == near(28.615)
        assert update["rider_online"] is True


# Checks the parts that happen before a rider exists.
async def test_payment_and_restaurant_changes_arrive(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """The customer sees that the payment arrived and that the food is made."""
    order_id, customer = await add_order(engine)
    order = await load_order(engine, order_id)
    restaurant = make_actor(ActorRole.RESTAURANT, str(order.restaurant_id))

    async with follow(server, customer, order_id) as stream:
        await stream.next("snapshot")
        await wait_until_listening(server, order_id)
        assert (await send(server.client, make_event(order_id))).status_code == 200
        update = await stream.next("tracking_update")
        assert update["payment_status"] == PaymentStatus.SUCCEEDED
        for status in ("ACCEPTED", "READY"):
            await set_status(server, restaurant, order_id, status)
            assert (await stream.next("tracking_update"))["status"] == status
        # A repeated request changes nothing, so nothing is sent.
        await set_status(server, restaurant, order_id, "READY")
        await stream.expect_silence(0.4)


# Checks the notifications of the worker, which is another process.
@pytest.mark.usefixtures("no_old_jobs")
async def test_dispatch_progress_arrives(
    server: LiveServer,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """The customer sees that the search has begun and that riders were asked."""
    await add_riders(engine, redis, settings, [1])
    message = await add_ready_order(engine)
    order = await load_order(engine, message.order_id)
    customer = make_actor(ActorRole.CUSTOMER, str(order.customer_id))

    async with follow(server, customer, order.id) as stream:
        assert (await stream.next("snapshot"))["dispatch_status"] == "NOT_STARTED"
        await wait_until_listening(server, order.id)
        await send_message(redis, settings, message)
        await make_consumer(engine, redis, settings).consume(stop)
        update = await stream.next("tracking_update")
        assert update["dispatch_status"] == "SEARCHING"
        await make_dispatcher(engine, redis, settings).process_due_jobs(stop)
        update = await stream.next("tracking_update")
        assert update["dispatch_status"] == "OFFER_PENDING"
        # Nobody has accepted, so nobody is named.
        assert update["rider_id"] is None


# --- Several orders, riders and customers ---


# Checks who gets which update.
async def test_updates_reach_exactly_the_right_customers(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """One rider with two orders informs both customers, and nobody else."""
    first_id, first, rider = await add_assigned_order(engine)
    second_id, second = await save_order(
        engine,
        make_ready_order(
            rider_id=uuid.UUID(rider.id), dispatch_status=DispatchStatus.ASSIGNED
        ),
    )
    other_id, other, other_rider = await add_assigned_order(engine)

    async with (
        follow(server, first, first_id) as first_stream,
        follow(server, second, second_id) as second_stream,
        follow(server, other, other_id) as other_stream,
    ):
        for stream in (first_stream, second_stream, other_stream):
            await stream.next("snapshot")
        for order_id in (first_id, second_id, other_id):
            await wait_until_listening(server, order_id)

        await ping(server, rider, 28.5, 77.5)
        for stream in (first_stream, second_stream):
            update = await stream.next("tracking_update")
            assert update["rider_location"]["lat"] == near(28.5)
        await other_stream.expect_silence(0.4)

        # The first order is over. Its customer must not see where the rider goes
        # with the other one.
        await set_status(server, rider, first_id, "PICKED_UP")
        await set_status(server, rider, first_id, "DELIVERED")
        await first_stream.until(status="DELIVERED")
        await ping(server, rider, 28.4, 77.4)
        update = await second_stream.next("tracking_update")
        assert update["rider_location"]["lat"] == near(28.4)
        await first_stream.expect_end()
        await ping(server, other_rider, 28.3, 77.3)
        update = await other_stream.next("tracking_update")
        assert update["rider_location"]["lat"] == near(28.3)


# Checks several browser tabs and several API processes.
async def test_all_streams_of_an_order_are_updated(
    server: LiveServer, engine: AsyncEngine
) -> None:
    """Pub/Sub reaches every process, and each gateway reaches all its streams."""
    order_id, customer, rider = await add_assigned_order(engine)

    async with (
        serve(server.app.state.settings) as other_server,
        follow(server, customer, order_id) as tab_1,
        follow(server, customer, order_id) as tab_2,
        follow(other_server, customer, order_id) as tab_3,
    ):
        streams = (tab_1, tab_2, tab_3)
        for stream in streams:
            await stream.next("snapshot")
        for one_server in (server, other_server):
            await wait_until_listening(one_server, order_id)
        redis = server.app.state.redis
        prefix = server.app.state.settings.redis_key_prefix
        channel = f"{prefix}:tracking:order:{order_id}"
        # The tabs of one process share a subscription.
        async with asyncio.timeout(5):
            while (await redis.pubsub_numsub(channel))[0][1] != 2:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)

        await ping(server, rider, 28.7, 77.1)
        for stream in streams:
            update = await stream.next("tracking_update")
            assert update["rider_location"]["lat"] == near(28.7)
        # One tab is closed, and the others continue.
        await tab_1.response.aclose()
        await ping(server, rider, 28.8, 77.1)
        for stream in (tab_2, tab_3):
            update = await stream.next("tracking_update")
            assert update["rider_location"]["lat"] == near(28.8)


# --- Documentation ---


# Checks what developers of clients can read.
async def test_endpoint_is_documented(client: AsyncClient) -> None:
    """The documentation names the stream, every refusal and the token."""
    schema = (await client.get("/openapi.json")).json()
    operation = schema["paths"]["/api/orders/{order_id}/track"]["get"]

    assert set(operation["responses"]) >= {"200", "401", "403", "404", "503"}
    assert "text/event-stream" in operation["responses"]["200"]["content"]
    assert operation["security"]
