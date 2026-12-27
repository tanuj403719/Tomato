"""Helpers for tests of the control center."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient, Response
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from tests.integration.acceptance import accept
from tests.integration.demo import (
    RESTAURANTS_PATH,
    open_browser,
    order,
    pay,
    read_actors,
    request_demo,
)
from tests.integration.dispatch import make_consumer, make_dispatcher
from tests.integration.order_api import TestActor
from tests.integration.outbox import make_publisher
from tests.integration.rider_locations import KM_PER_DEGREE

DEMO_OPERATIONS_PATH = "/api/demo/operations"
VIEWS = ("overview", "riders", "orders", "activity", "metrics", "workers")


# Plays all roles of one demonstration.
class Visitor:
    """Somebody who tries out the demonstration.

    Attributes:
        browser: Client with the cookie of the session.
        id: ID of the session.
        customers: Its three customers, sorted by name.
        restaurants: Its three restaurants, in the order of the session.
        customer: Its customer.
        restaurant: Its restaurant.
        riders: Its three riders, sorted by name.
        latitude: Where the restaurant is. The API chooses the place at random.
        longitude: Likewise.
    """

    # Reads who belongs to the session.
    def __init__(
        self,
        browser: AsyncClient,
        session: dict[str, Any],
        places: list[dict[str, Any]],
    ) -> None:
        """Create a visitor.

        Args:
            browser: Client that has started the session.
            session: Body of the answer.
            places: Descriptions of its restaurants.
        """
        self.browser = browser
        self.id = uuid.UUID(session["id"])
        # Most tests need only the first customer and the first restaurant.
        self.customers, self.restaurants = read_actors(session)
        self.customer, self.restaurant = self.customers[0], self.restaurants[0]
        self.riders = [
            TestActor(rider["id"], rider["token"]) for rider in session["riders"]
        ]
        [place] = [item for item in places if item["id"] == self.restaurant.id]
        self.latitude: float = place["latitude"]
        self.longitude: float = place["longitude"]

    # Asks the control center.
    async def look(self, view: str, **query: Any) -> dict[str, Any]:
        """Return a successful answer of the control center.

        Args:
            view: End of the address, such as ``overview``.
            **query: Values for the query string.
        """
        response = await self.request(view, **query)
        assert response.status_code == 200, response.text
        return response.json()

    # Asks the control center for something that may fail.
    async def request(self, view: str, **query: Any) -> Response:
        """Return any answer of the control center.

        Args:
            view: End of the address.
            **query: Values for the query string.
        """
        return await self.browser.get(f"{DEMO_OPERATIONS_PATH}/{view}", params=query)

    # Brings riders online.
    async def go_online(self, *numbers: int, distance_km: float = 0.5) -> None:
        """Send one location for each of these riders.

        Args:
            *numbers: Places of the riders in the list.
            distance_km: Distance from the restaurant.
        """
        for number in numbers:
            rider = self.riders[number]
            response = await self.browser.post(
                f"/api/riders/{rider.id}/location",
                json={
                    "lat": self.latitude + distance_km / KM_PER_DEGREE,
                    "lng": self.longitude,
                },
                headers=rider.headers,
            )
            assert response.status_code == 200, response.text

    # Moves an order one step forward.
    async def advance(self, order_id: str, status: str, actor: TestActor) -> None:
        """Change the status of an order.

        Args:
            order_id: Order to change.
            status: Its next status.
            actor: Who does it.
        """
        response = await self.browser.post(
            f"/api/orders/{order_id}/status",
            json={"status": status},
            headers=actor.headers,
        )
        assert response.status_code == 200, response.text

    # Places an order without paying.
    async def place(self, customer: int = 0, restaurant: int = 0) -> str:
        """Return the ID of a new order.

        Args:
            customer: Place of the customer in the list.
            restaurant: Place of the restaurant in the list.
        """
        placed = await order(
            self.browser, self.customers[customer], self.restaurants[restaurant]
        )
        return placed["id"]

    # Places an order and pays for it.
    async def place_paid(self, customer: int = 0, restaurant: int = 0) -> str:
        """Return the ID of an order that waits for its restaurant.

        Args:
            customer: Place of the customer in the list.
            restaurant: Place of the restaurant in the list.
        """
        order_id = await self.place(customer, restaurant)
        paid = await pay(self.browser, self.customers[customer], order_id)
        assert paid.status_code == 200, paid.text
        return order_id

    # Brings an order to the point where dispatch begins.
    async def make_ready(self, customer: int = 0, restaurant: int = 0) -> str:
        """Order, pay, accept and cook. Return the ID of the order.

        Args:
            customer: Place of the customer in the list.
            restaurant: Place of the restaurant in the list.
        """
        order_id = await self.place_paid(customer, restaurant)
        await self.advance(order_id, "ACCEPTED", self.restaurants[restaurant])
        await self.advance(order_id, "READY", self.restaurants[restaurant])
        return order_id

    # Takes an order.
    async def accept(self, number: int, order_id: str) -> None:
        """Let a rider accept the offer they have received.

        Args:
            number: Place of the rider in the list.
            order_id: Order that was offered.
        """
        rider = self.riders[number]
        offers = await self.browser.get(
            f"/api/riders/{rider.id}/offers", headers=rider.headers
        )
        [offer] = [offer for offer in offers.json() if offer["order_id"] == order_id]
        response = await accept(
            self.browser, uuid.UUID(rider.id), offer["offer_id"], rider
        )
        assert response.status_code == 200, response.text

    # Brings an order to its customer.
    async def deliver(self, number: int, order_id: str) -> None:
        """Pick up and deliver an order.

        Args:
            number: Place of the assigned rider in the list.
            order_id: Order to deliver.
        """
        await self.advance(order_id, "PICKED_UP", self.riders[number])
        await self.advance(order_id, "DELIVERED", self.riders[number])


# Lets somebody start a demonstration.
@asynccontextmanager
async def open_visitor(
    app: FastAPI, address: str = "192.0.2.1"
) -> AsyncIterator[Visitor]:
    """Open a browser and start a session in it.

    Args:
        app: The application.
        address: Network address of the visitor.
    """
    async with open_browser(app, address) as browser:
        yield await start_visit(browser)


# Starts a demonstration in an open browser.
async def start_visit(browser: AsyncClient) -> Visitor:
    """Return a visitor with a new session.

    Args:
        browser: Client without a session.
    """
    response = await request_demo(browser)
    assert response.status_code == 201, response.text
    restaurants = (await browser.get(RESTAURANTS_PATH)).json()["restaurants"]
    return Visitor(browser, response.json(), restaurants)


# Does what both workers do, once and in sequence.
async def run_workers(engine: AsyncEngine, redis: Redis, settings: Settings) -> None:
    """Publish the waiting events, create the jobs and make the offers.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the test.
    """
    stop = asyncio.Event()
    await make_publisher(engine, redis, settings).publish_batch(stop)
    await make_consumer(engine, redis, settings).consume(stop)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)
