"""Tests of the limits that keep one demonstration from using up the server.

Each test sets small limits, so that a few requests are enough to reach them.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import OrderStatusHistory
from app.repositories.demo_scopes import DemoScopeRepository
from tests.integration.database import wait_until_blocked
from tests.integration.demo import (
    SESSION_PATH,
    open_browser,
    open_demo_app,
    order,
    request_demo,
    start_demo,
)
from tests.integration.operations import start_visit
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    load_orders,
    order_body,
    place_order,
)
from tests.integration.tracking import LiveServer, follow, serve, track_path

pytestmark = pytest.mark.integration

LOCATION = {"lat": 28.61, "lng": 77.03}


# Opens a browser with a demonstration.
@asynccontextmanager
async def open_demo(settings: Settings, **limits: Any) -> AsyncIterator[AsyncClient]:
    """Start an application with small limits, and a demonstration.

    Args:
        settings: Settings of the test.
        **limits: Limits to replace.

    Yields:
        The visitor's browser. ``app`` of its transport is the application.
    """
    async with open_demo_app(settings, **limits) as app, open_browser(app) as browser:
        yield browser


# Reads the riders of a demonstration.
async def read_riders(browser: AsyncClient) -> list[TestActor]:
    """Return the riders of the visitor's session, with their tokens.

    Args:
        browser: The visitor's browser.
    """
    session = (await browser.get(SESSION_PATH)).json()["session"]
    return [TestActor(rider["id"], rider["token"]) for rider in session["riders"]]


# Checks the form of a refusal.
def assert_must_wait(response: Response) -> None:
    """Fail unless the answer is 429 and says how long to wait.

    Args:
        response: Answer to one request too many.
    """
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert response.json() == {"detail": "Too many requests. Please wait a moment."}


# --- Number of orders ---


# Checks the limit under the hardest condition.
async def test_simultaneous_orders_cannot_exceed_the_quota(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Of 20 orders at the same moment, exactly as many as allowed are created."""
    async with open_demo(
        settings, demo_max_orders=5, demo_requests_per_second=1000
    ) as browser:
        customer, restaurant = await start_demo(browser)

        answers = await asyncio.gather(
            *(place_order(browser, customer, order_body(restaurant)) for _ in range(20))
        )

    codes = [answer.status_code for answer in answers]
    assert codes.count(201) == 5
    assert codes.count(429) == 15
    # A refused order leaves nothing behind, not even a part of it.
    orders = await load_orders(engine, customer)
    assert len(orders) == 5
    async with AsyncSession(engine) as session:
        entries = await session.scalar(
            select(func.count())
            .select_from(OrderStatusHistory)
            .where(OrderStatusHistory.order_id.in_([saved.id for saved in orders]))
        )
    assert entries == 5


# Checks that three customers are not three times the quota.
async def test_the_quota_belongs_to_the_whole_demo(settings: Settings) -> None:
    """Orders of all customers count together, also at the same moment."""
    async with open_demo(
        settings, demo_max_orders=5, demo_requests_per_second=1000
    ) as browser:
        visitor = await start_visit(browser)

        answers = await asyncio.gather(
            *(
                place_order(
                    browser,
                    visitor.customers[number % 3],
                    order_body(visitor.restaurants[number % 3]),
                )
                for number in range(18)
            )
        )

    codes = [answer.status_code for answer in answers]
    assert (codes.count(201), codes.count(429)) == (5, 13)


# Checks that retrying stays safe at the limit.
async def test_repeated_requests_do_not_count(
    settings: Settings, engine: AsyncEngine
) -> None:
    """The same key returns the existing order, however often it is sent."""
    async with open_demo(settings, demo_max_orders=2) as browser:
        customer, restaurant = await start_demo(browser)
        body = order_body(restaurant)
        first = await place_order(browser, customer, body, "first")
        repeated = [
            await place_order(browser, customer, body, "first") for _ in range(5)
        ]
        second = await place_order(browser, customer, body, "second")
        third = await place_order(browser, customer, body, "third")
        # The limit is reached now. Whoever repeats an old request still gets its order.
        late = await place_order(browser, customer, body, "first")

    assert first.status_code == second.status_code == 201
    assert {answer.status_code for answer in repeated} == {200}
    assert third.status_code == 429
    assert "limit of orders" in third.json()["detail"]
    # Waiting does not help, so nothing suggests it.
    assert "Retry-After" not in third.headers
    assert late.status_code == 200
    assert late.json()["id"] == first.json()["id"]
    assert len(await load_orders(engine, customer)) == 2


# Checks for whom the limit exists.
async def test_the_quota_belongs_to_a_single_demo(settings: Settings) -> None:
    """Other demonstrations and ordinary customers are not affected."""
    async with (
        open_demo_app(settings, demo_max_orders=1) as app,
        open_browser(app) as browser,
        open_browser(app, "192.0.2.2") as other_browser,
    ):
        customer, restaurant = await start_demo(browser)
        await order(browser, customer, restaurant)
        refused = await place_order(browser, customer, order_body(restaurant))
        others = await start_demo(other_browser)
        await order(other_browser, *others)
        [ordinary] = await create_actors(browser, "customers")
        [ordinary_restaurant] = await create_actors(browser, "restaurants")
        for _ in range(3):
            await order(browser, ordinary, ordinary_restaurant)

    assert refused.status_code == 429


# Checks the moment between the check of the token and the new order.
async def test_no_order_is_created_after_the_end_of_the_demo(
    settings: Settings, engine: AsyncEngine
) -> None:
    """If the demonstration ends while an order is being saved, the order is undone.

    Ending and saving an order wait for each other. This test plays the end that comes
    first by a moment: it holds the session while the order is already being saved.
    """
    async with open_demo(settings) as browser:
        customer, restaurant = await start_demo(browser)
        demo = (await browser.get(SESSION_PATH)).json()["session"]
        demo_id = uuid.UUID(demo["id"])
        async with AsyncSession(engine) as session:
            scopes = DemoScopeRepository(session)
            assert await scopes.end(demo_id) is not None
            request = asyncio.create_task(
                place_order(browser, customer, order_body(restaurant))
            )
            await wait_until_blocked(engine)
            await session.commit()
        response = await request

    assert response.status_code == 401
    assert response.json() == {"detail": "The demo session has ended"}
    assert await load_orders(engine, customer) == []


# --- Number of requests ---


# Checks the general limit.
async def test_a_flood_of_requests_is_refused(settings: Settings) -> None:
    """All actors of a demonstration share one limit. Others do not notice."""
    async with (
        # One per second means at most five at once.
        open_demo_app(settings, demo_requests_per_second=1) as app,
        open_browser(app) as browser,
        open_browser(app, "192.0.2.2") as other_browser,
    ):
        customer, restaurant = await start_demo(browser)
        other_customer, _ = await start_demo(other_browser)
        [ordinary] = await create_actors(browser, "customers")

        answers = [
            await browser.get(ORDERS_PATH, headers=actor.headers)
            for actor in (customer, restaurant) * 3
        ]
        other = await other_browser.get(ORDERS_PATH, headers=other_customer.headers)
        ordinary_answers = [
            await browser.get(ORDERS_PATH, headers=ordinary.headers) for _ in range(20)
        ]

    assert [answer.status_code for answer in answers[:5]] == [200] * 5
    assert_must_wait(answers[5])
    assert other.status_code == 200
    assert {answer.status_code for answer in ordinary_answers} == {200}


# Checks requests that use the cookie instead of a token.
async def test_a_flood_of_requests_for_new_tokens_is_refused(
    settings: Settings,
) -> None:
    """Reading or continuing the session counts as well."""
    async with open_demo(settings, demo_requests_per_second=1) as browser:
        await start_demo(browser)
        answers = [await browser.get(SESSION_PATH) for _ in range(3)]
        answers += [await request_demo(browser) for _ in range(3)]

    assert [answer.status_code for answer in answers[:5]] == [200] * 5
    assert_must_wait(answers[5])


# Checks the limit for each rider.
async def test_a_flood_of_locations_is_refused(settings: Settings) -> None:
    """One rider who sends too much stops neither the others nor ordinary riders."""
    async with open_demo(settings, demo_locations_per_second=1) as browser:
        await start_demo(browser)
        riders = await read_riders(browser)
        [ordinary] = await create_actors(browser, "riders")

        # Reports one position.
        async def move(rider: TestActor) -> Response:
            """Send the same position again."""
            return await browser.post(
                f"/api/riders/{rider.id}/location", json=LOCATION, headers=rider.headers
            )

        answers = [await move(riders[0]) for _ in range(6)]
        neighbour = await move(riders[1])
        ordinary_answers = [await move(ordinary) for _ in range(20)]

    assert [answer.status_code for answer in answers[:5]] == [200] * 5
    assert_must_wait(answers[5])
    assert neighbour.status_code == 200
    assert {answer.status_code for answer in ordinary_answers} == {200}


# Checks the limit on the most expensive request of a rider.
async def test_a_flood_of_acceptances_is_refused(settings: Settings) -> None:
    """Trying offers one after another is slowed down."""
    async with open_demo(settings, demo_acceptances_per_second=1) as browser:
        await start_demo(browser)
        riders = await read_riders(browser)

        # Tries an offer that does not exist.
        async def guess(rider: TestActor) -> Response:
            """Accept an invented offer."""
            return await browser.post(
                f"/api/riders/{rider.id}/offers/{uuid.uuid4()}/accept",
                headers=rider.headers,
            )

        answers = [await guess(riders[0]) for _ in range(6)]
        neighbour = await guess(riders[1])

    assert [answer.status_code for answer in answers[:5]] == [404] * 5
    assert_must_wait(answers[5])
    assert neighbour.status_code == 404


# Checks the limit of the control center.
async def test_a_flood_of_control_center_requests_is_refused(
    settings: Settings,
) -> None:
    """The control center has a limit of its own. Everything else goes on."""
    async with open_demo(settings, demo_operations_per_second=1) as browser:
        customer, restaurant = await start_demo(browser)
        answers = [await browser.get("/api/demo/operations/overview") for _ in range(6)]
        # The delivery itself must never stop because somebody watches too eagerly.
        await order(browser, customer, restaurant)

    assert [answer.status_code for answer in answers[:5]] == [200] * 5
    assert_must_wait(answers[5])


# --- Number of live connections ---


# Checks the limit on streams.
async def test_a_demo_cannot_use_up_the_live_connections(settings: Settings) -> None:
    """A place becomes free as soon as a stream ends."""
    limits = settings.model_copy(update={"demo_max_streams": 2})
    async with serve(limits) as server, AsyncExitStack() as streams:
        customer, restaurant = await start_demo(server.client)
        order_id = (await order(server.client, customer, restaurant))["id"]
        other_order_id = (await order(server.client, customer, restaurant))["id"]

        # Opens a stream that lasts until the end of the test.
        await streams.enter_async_context(follow(server, customer, order_id))
        async with follow(server, customer, other_order_id):
            refused = await server.client.get(
                track_path(order_id), headers=customer.headers
            )
            async with (
                open_other_demo(server) as (other, other_order),
                follow(server, other, other_order),
            ):
                assert server.gateway.stream_count == 3
        async with asyncio.timeout(8):
            while server.gateway.stream_count > 1:
                await asyncio.sleep(0.01)
        async with follow(server, customer, other_order_id) as stream:
            await stream.next("snapshot")

    assert refused.status_code == 429
    assert "too many live connections" in refused.json()["detail"]
    # Nothing is remembered about streams that are gone.
    assert not server.gateway._demo_streams


# Starts a second demonstration at the same server.
@asynccontextmanager
async def open_other_demo(
    server: LiveServer,
) -> AsyncIterator[tuple[TestActor, uuid.UUID]]:
    """Open another browser with an order of its own.

    Args:
        server: Server that already has a demonstration.

    Yields:
        The other customer and their order.
    """
    async with AsyncClient(base_url=server.client.base_url, timeout=10) as browser:
        customer, restaurant = await start_demo(browser)
        yield customer, (await order(browser, customer, restaurant))["id"]
