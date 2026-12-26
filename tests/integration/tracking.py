"""Helpers for tests of live tracking.

HTTPX can call an application directly in memory, but then it waits for the end of
a response. Streams need a real server and a real network connection.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import uvicorn
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.main import create_app
from app.models import Order
from app.services.tracking_gateway import TrackingGateway
from tests.integration.dispatch import load_order
from tests.integration.factories import make_assigned_order, make_order
from tests.integration.order_api import TestActor, make_actor


# Describes a running server.
@dataclass(frozen=True)
class LiveServer:
    """An application behind a real port.

    Attributes:
        client: HTTP client that is connected to it.
        gateway: Its tracking gateway.
        app: The application.
        uvicorn: The server itself.
    """

    client: AsyncClient
    gateway: TrackingGateway
    app: Any
    uvicorn: uvicorn.Server


# Runs the application the way it runs in production.
@asynccontextmanager
async def serve(settings: Settings) -> AsyncIterator[LiveServer]:
    """Start Uvicorn on a free port and stop it afterwards.

    Args:
        settings: Settings of the application.

    Yields:
        The server, ready for requests.
    """
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_config=None))
    task = asyncio.create_task(server.serve())
    async with asyncio.timeout(10):
        while not server.started:
            await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        async with AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=10
        ) as client:
            yield LiveServer(client, app.state.tracking_gateway, app, server)
    finally:
        server.should_exit = True
        async with asyncio.timeout(15):
            await task


# Reads one stream in the background.
class EventStream:
    """Collects the events of a stream.

    Attributes:
        response: The response, whose headers have arrived.
        heartbeats: Number of heartbeats so far.
    """

    # Starts to read.
    def __init__(self, response: Response) -> None:
        """Create the reader.

        Args:
            response: Open response with status 200.
        """
        self.response = response
        self.heartbeats = 0
        self._events: asyncio.Queue[tuple[str, dict[str, Any]] | None] = (
            asyncio.Queue()
        )
        self._reader = asyncio.create_task(self._read())

    # Turns lines into events.
    async def _read(self) -> None:
        """Put every event into the queue, and None when the server is done."""
        name = ""
        async for line in self.response.aiter_lines():
            if line.startswith(":"):
                self.heartbeats += 1
            elif line.startswith("event: "):
                name = line.removeprefix("event: ")
            elif line.startswith("data: "):
                self._events.put_nowait((name, json.loads(line[6:])))
        self._events.put_nowait(None)

    # Waits for the next event.
    async def next(self, name: str) -> dict[str, Any]:
        """Return the content of the next event.

        Args:
            name: The type it must have.
        """
        async with asyncio.timeout(8):
            event = await self._events.get()
        assert event is not None, "The stream has ended"
        assert event[0] == name, event
        return event[1]

    # Waits for a certain state.
    async def until(self, **expected: Any) -> dict[str, Any]:
        """Skip events until one contains all expected values.

        Args:
            **expected: Fields and their values.
        """
        async with asyncio.timeout(8):
            while event := await self._events.get():
                if expected.items() <= event[1].items():
                    return event[1]
        raise AssertionError("The stream has ended")

    # Checks that nothing happens.
    async def expect_silence(self, seconds: float) -> None:
        """Fail if an event arrives within some time.

        Args:
            seconds: How long to wait.
        """
        await asyncio.sleep(seconds)
        assert self._events.empty(), self._events.get_nowait()

    # Checks that the server has ended the stream.
    async def expect_end(self) -> None:
        """Fail if there is another event, or if the stream stays open."""
        async with asyncio.timeout(8):
            assert await self._events.get() is None

    # Ends the reader.
    async def close(self) -> None:
        """Stop reading."""
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)


# Names the address of a stream.
def track_path(order_id: uuid.UUID) -> str:
    """Return the path for following an order.

    Args:
        order_id: The order.
    """
    return f"/api/orders/{order_id}/track"


# Follows an order.
@asynccontextmanager
async def follow(
    server: LiveServer, customer: TestActor, order_id: uuid.UUID
) -> AsyncIterator[EventStream]:
    """Open a stream and disconnect at the end of the block.

    Args:
        server: Server to connect to.
        customer: Actor whose token is sent.
        order_id: Order to follow.

    Yields:
        The stream. Its first event was not read yet.
    """
    async with server.client.stream(
        "GET", track_path(order_id), headers=customer.headers
    ) as response:
        assert response.status_code == 200, await response.aread()
        stream = EventStream(response)
        try:
            yield stream
        finally:
            await stream.close()


# Waits until the gateway hears notifications.
async def wait_until_listening(server: LiveServer, order_id: uuid.UUID) -> None:
    """Wait for the subscription, so that a test can rely on notifications.

    Args:
        server: Server whose gateway is meant.
        order_id: Order that is followed.
    """
    redis, settings = server.app.state.redis, server.app.state.settings
    channel = f"{settings.redis_key_prefix}:tracking:order:{order_id}"
    async with asyncio.timeout(8):
        while not (await redis.pubsub_numsub(channel))[0][1]:
            await asyncio.sleep(0.01)
    # The confirmation causes one more look at the order.
    await asyncio.sleep(0.3)


# Saves an order and its customer.
async def save_order(engine: AsyncEngine, order: Order) -> tuple[uuid.UUID, TestActor]:
    """Store an order from the factories.

    Args:
        engine: Engine connected to the test database.
        order: Unsaved order.

    Returns:
        ID of the order, and its customer with a token.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(order)
        await session.commit()
    return order.id, make_actor(ActorRole.CUSTOMER, str(order.customer_id))


# Saves an order that nobody delivers yet.
async def add_order(engine: AsyncEngine, **values: Any) -> tuple[uuid.UUID, TestActor]:
    """Store a new order.

    Args:
        engine: Engine connected to the test database.
        **values: Order values that replace the defaults.

    Returns:
        ID of the order, and its customer with a token.
    """
    return await save_order(engine, make_order(**values))


# Saves an order that is on its way.
async def add_assigned_order(
    engine: AsyncEngine, **values: Any
) -> tuple[uuid.UUID, TestActor, TestActor]:
    """Store an order that a rider has accepted.

    Args:
        engine: Engine connected to the test database.
        **values: Order values that replace the defaults.

    Returns:
        ID of the order, its customer and its rider, both with tokens.
    """
    order_id, customer = await save_order(engine, make_assigned_order(**values))
    rider_id = (await load_order(engine, order_id)).rider_id
    return order_id, customer, make_actor(ActorRole.RIDER, str(rider_id))


# Moves a rider through the API.
async def ping(server: LiveServer, rider: TestActor, lat: float, lng: float) -> None:
    """Send a rider's position.

    Args:
        server: Server to send it to.
        rider: The rider.
        lat: Degrees north.
        lng: Degrees east.
    """
    response = await server.client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": lat, "lng": lng},
        headers=rider.headers,
    )
    assert response.status_code == 200


# Moves an order forward through the API.
async def set_status(
    server: LiveServer, actor: TestActor, order_id: uuid.UUID, status: str
) -> None:
    """Change the status of an order.

    Args:
        server: Server to send the request to.
        actor: Actor who may do that.
        order_id: Order to change.
        status: New status.
    """
    response = await server.client.post(
        f"/api/orders/{order_id}/status",
        json={"status": status},
        headers=actor.headers,
    )
    assert response.status_code == 200, response.text


# Changes an order without telling anybody.
async def change_silently(
    engine: AsyncEngine, order_id: uuid.UUID, **values: Any
) -> None:
    """Update an order directly, as if its notification had been lost.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to change.
        **values: New values.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(update(Order).where(Order.id == order_id).values(values))


# Checks that nothing is left over.
def is_idle(gateway: TrackingGateway) -> bool:
    """Return whether a gateway has forgotten every order and channel.

    Args:
        gateway: Gateway to look at.
    """
    return not (
        gateway.stream_count or gateway._orders or gateway._channels or gateway._dirty
    )
