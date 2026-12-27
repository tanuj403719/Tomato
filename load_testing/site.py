"""A small, controlled scene: one restaurant and a few riders, away from the city."""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from typing import Any

from load_testing.api import Account, Api, new_key

PING_SECONDS = 5


# Holds the people of one scene.
class Site:
    """A place where a test decides what every rider does.

    Sites are far away from each other and from the city, so each rider gets offers
    only for the orders of the own site.
    """

    # Stores the client and the place.
    def __init__(self, api: Api, number: int) -> None:
        """Choose the place. Nothing is sent.

        Args:
            api: Client for the backend.
            number: Different for each site.
        """
        self.api = api
        self.place = {"lat": 20.0 + number, "lng": 75.0}
        self.riders: list[Account] = []

    # Creates the people.
    async def create(
        self, riders: int, capacity: int, *, are_online: bool = True
    ) -> None:
        """Create the actors and put the riders online.

        Args:
            riders: Number of riders.
            capacity: Most orders per rider.
            are_online: Whether the riders send their first location.
        """
        actors = await self.api.create_actors(riders, 1, 1, self.place, capacity)
        self.riders = [Account.from_credentials(item) for item in actors["riders"]]
        [self.restaurant] = map(Account.from_credentials, actors["restaurants"])
        [self.customer] = map(Account.from_credentials, actors["customers"])
        if are_online:
            await self.ping()

    # Reports all riders as present.
    async def ping(self) -> None:
        """Send one location per rider, within 3 km of the restaurant."""
        await asyncio.gather(
            *(
                self.api.send_location(rider, self.place["lat"], self.place["lng"])
                for rider in self.riders
            )
        )

    # Keeps the riders online.
    @contextlib.asynccontextmanager
    async def staying_online(self) -> AsyncIterator[None]:
        """Send locations every few seconds until the block ends."""

        # Repeats until it is cancelled.
        async def repeat() -> None:
            """Wait, then send all locations."""
            while True:
                await asyncio.sleep(PING_SECONDS)
                await self.ping()

        task = asyncio.create_task(repeat())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # Creates an order that waits for its restaurant.
    async def make_paid_order(self) -> str:
        """Place an order and pay for it. From now on, the restaurant's time is running.

        Returns:
            ID of the order.
        """
        answer = await self.api.place_order(
            self.customer, self.restaurant, self.place, new_key()
        )
        assert answer is not None and answer.status == 201
        order_id = answer.json()["id"]
        await self.api.pay(order_id)
        return order_id

    # Creates an order that needs a rider.
    async def make_ready_order(self) -> str:
        """Place an order, pay for it, and prepare the food.

        Returns:
            ID of the order.
        """
        order_id = await self.make_paid_order()
        for status in ("ACCEPTED", "READY"):
            answer = await self.api.set_status(self.restaurant, order_id, status)
            assert answer is not None and answer.status == 200
        return order_id

    # Waits for the dispatch worker.
    async def wait_for_offers(
        self, order_ids: list[str], per_order: int, seconds: float = 30
    ) -> dict[str, list[tuple[Account, dict[str, Any]]]]:
        """Return the riders and offers of each order.

        Args:
            order_ids: Orders that are READY.
            per_order: How many riders are asked for each order.
            seconds: Longest time to wait.

        Raises:
            TimeoutError: If some offers did not appear.
        """
        async with asyncio.timeout(seconds):
            while True:
                found: dict[str, list[tuple[Account, dict[str, Any]]]] = {
                    order_id: [] for order_id in order_ids
                }
                lists = await asyncio.gather(
                    *(self.api.list_offers(rider) for rider in self.riders)
                )
                for rider, offers in zip(self.riders, lists, strict=True):
                    for offer in offers:
                        if offer["order_id"] in found:
                            found[offer["order_id"]].append((rider, offer))
                if all(len(offers) >= per_order for offers in found.values()):
                    return found
                await asyncio.sleep(0.05)

    # Finishes a delivery.
    async def deliver(self, rider: Account, order_id: str) -> None:
        """Pick an order up and deliver it.

        Args:
            rider: Rider who has the order.
            order_id: The order.
        """
        for status in ("PICKED_UP", "DELIVERED"):
            answer = await self.api.set_status(rider, order_id, status)
            assert answer is not None and answer.status == 200

    # Accepts at a given moment.
    async def accept_at(
        self, moment: float, rider: Account, offer: dict[str, Any]
    ) -> int | None:
        """Accept an offer at a time of ``time.monotonic()``.

        Args:
            moment: When to send the request.
            rider: Who accepts.
            offer: The offer.

        Returns:
            The HTTP status, or None after a technical failure.
        """
        await asyncio.sleep(max(moment - time.monotonic(), 0))
        answer = await self.api.accept(rider, offer["offer_id"])
        return None if answer is None else answer.status
