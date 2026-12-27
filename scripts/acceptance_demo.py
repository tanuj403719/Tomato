"""Watch riders compete for orders during development.

The backend, the outbox publisher and the dispatch worker must be running, the
worker with parallel offers:

    DISPATCH_OFFER_BATCH_SIZE=3 uv run python -m app.workers.dispatch_worker

Then run from the project root:

    uv run python -m scripts.acceptance_demo run
    uv run python -m scripts.acceptance_demo prepare

``run`` shows everything by itself in a few seconds. ``prepare`` creates an order,
keeps three riders online and leaves accepting to you. Both use only the public API
and save their test data in the development database.
"""

import argparse
import asyncio
import random
import sys
import time
import uuid
from argparse import Namespace
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx

from app.core.config import Settings, get_settings
from scripts.payment_webhook_demo import send_event

RIDERS = 3
PING_SECONDS = 5
WAIT_SECONDS = 20


# Talks to the running backend.
class Demo:
    """Some riders, a restaurant and a customer at a random place.

    The random place keeps orders and riders of earlier runs far away.
    """

    # Stores the connection.
    def __init__(
        self, http: httpx.AsyncClient, settings: Settings, rider_count: int = RIDERS
    ) -> None:
        """Prepare a demonstration without sending anything.

        Args:
            http: Client with the address of the backend.
            settings: Settings with the payment signing secret.
            rider_count: How many riders take part.
        """
        self._http = http
        self._settings = settings
        self._rider_count = rider_count
        self.place = {
            "lat": round(random.uniform(27, 28), 4),
            "lng": round(random.uniform(75, 76), 4),
        }
        self.riders: list[dict] = []

    # Sends one request as an actor.
    async def call(
        self, actor: dict | None, method: str, path: str, **options: object
    ) -> httpx.Response:
        """Send a request to the backend.

        Args:
            actor: Actor whose token is sent, or None.
            method: HTTP method.
            path: Path without the address.
            **options: Further options of HTTPX, such as ``json``.
        """
        headers = {"Authorization": f"Bearer {actor['token']}"} if actor else {}
        headers |= options.pop("headers", {})
        return await self._http.request(method, path, headers=headers, **options)

    # Creates everyone who takes part.
    async def create_actors(self, capacity: int) -> None:
        """Create the actors and put the riders online.

        Args:
            capacity: Most active orders per rider.
        """
        response = await self.call(
            None,
            "POST",
            "/api/eval/actors",
            json={
                "riders": self._rider_count,
                "restaurants": 1,
                "customers": 1,
                "near": self.place,
                "rider_capacity": capacity,
            },
        )
        if response.status_code == 404:
            sys.exit("Set EVAL_API_ENABLED=true in .env and restart the backend")
        actors = response.raise_for_status().json()
        self.riders = actors["riders"]
        [self.restaurant] = actors["restaurants"]
        [self.customer] = actors["customers"]
        await self.ping()

    # Reports all riders as present.
    async def ping(self) -> None:
        """Send one location per rider, within 3 km of the restaurant."""
        for rider in self.riders:
            path = f"/api/riders/{rider['id']}/location"
            response = await self.call(rider, "POST", path, json=self.place)
            response.raise_for_status()

    # Keeps riders online while something else happens.
    @asynccontextmanager
    async def pinging(self) -> AsyncIterator[None]:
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

    # Creates an order that needs a rider.
    async def create_ready_order(self) -> str:
        """Place an order, pay for it and let the restaurant prepare it.

        Returns:
            ID of the order.
        """
        order_id = await self.place_order()
        await self.pay(order_id)
        for status in ("ACCEPTED", "READY"):
            answer = await self.set_status(self.restaurant, order_id, status)
            answer.raise_for_status()
        return order_id

    # Creates an order.
    async def place_order(self) -> str:
        """Place an order for 500 as the customer.

        Returns:
            ID of the order.
        """
        response = await self.call(
            self.customer,
            "POST",
            "/api/orders",
            headers={"Idempotency-Key": str(uuid.uuid4())},
            json={
                "restaurant_id": self.restaurant["id"],
                "delivery_address": "Demo address",
                "delivery_location": self.place,
                "total": 500,
            },
        )
        return response.raise_for_status().json()["id"]

    # Pays for an order.
    async def pay(self, order_id: str) -> None:
        """Send the message of the payment provider. No real money is involved.

        Args:
            order_id: Order that was paid.
        """
        event = Namespace(
            order_id=order_id,
            event_id=f"event-{order_id}",
            amount=500,
            bad_signature=False,
            url=str(self._http.base_url).rstrip("/"),
        )
        (await asyncio.to_thread(send_event, self._settings, event)).raise_for_status()

    # Moves an order forward.
    async def set_status(
        self, actor: dict, order_id: str, status: str
    ) -> httpx.Response:
        """Ask for a new status.

        Args:
            actor: Restaurant or rider.
            order_id: Order to change.
            status: Wanted status.
        """
        return await self.call(
            actor, "POST", f"/api/orders/{order_id}/status", json={"status": status}
        )

    # Reads what a rider can accept.
    async def get_offers(self, rider: dict) -> list[dict]:
        """Return the valid offers of a rider.

        Args:
            rider: Rider whose offers to read.
        """
        response = await self.call(rider, "GET", f"/api/riders/{rider['id']}/offers")
        return response.raise_for_status().json()

    # Waits for the dispatch worker.
    async def wait_for_offers(self, order_id: str) -> list[str]:
        """Return the offer of each rider for an order.

        Args:
            order_id: Order that was made READY.

        Returns:
            The offer IDs in the sequence of the riders.
        """
        give_up_at = time.monotonic() + WAIT_SECONDS
        found: list[str] = []
        while time.monotonic() < give_up_at:
            found = [
                offer["offer_id"]
                for rider in self.riders
                for offer in await self.get_offers(rider)
                if offer["order_id"] == order_id
            ]
            if len(found) == self._rider_count:
                return found
            await asyncio.sleep(0.2)
        sys.exit(
            f"Only {len(found)} of {self._rider_count} riders got an offer. Are the "
            "outbox publisher and the dispatch worker running? For several riders, "
            "the worker must be started with DISPATCH_OFFER_BATCH_SIZE=3."
        )

    # Accepts an offer.
    async def accept(self, number: int, offer_id: str) -> httpx.Response:
        """Accept an offer as one of the riders.

        Args:
            number: Index of the rider.
            offer_id: Offer to accept.
        """
        rider = self.riders[number]
        return await self.call(
            rider, "POST", f"/api/riders/{rider['id']}/offers/{offer_id}/accept"
        )


# Prints one answer.
def show(label: str, response: httpx.Response) -> None:
    """Print who did what and how the backend answered.

    Args:
        label: Description of the request.
        response: The answer.
    """
    body = response.json()
    # An order has many fields; these are the interesting ones.
    names = ("detail", "status", "dispatch_status", "rider_id")
    parts = [f"{name}={body[name]}" for name in names if name in body]
    print(f"  {label}: HTTP {response.status_code}  {'  '.join(parts)}")


# Shows the whole story without any help.
async def run_everything(demo: Demo) -> None:
    """Let riders compete for an order, and a rider for two orders.

    Args:
        demo: Prepared demonstration.
    """
    await demo.create_actors(capacity=1)
    async with demo.pinging():
        print("1. Three riders accept the same order at the same moment")
        first = await demo.create_ready_order()
        offers = await demo.wait_for_offers(first)
        answers = await asyncio.gather(
            *(demo.accept(number, offer) for number, offer in enumerate(offers))
        )
        for number, answer in enumerate(answers):
            show(f"rider {number}", answer)
        [winner] = [n for n, answer in enumerate(answers) if answer.is_success]
        rider = demo.riders[winner]

        print("2. The winner sends the same request again")
        show(f"rider {winner}", await demo.accept(winner, offers[winner]))

        print("3. The winner collects and delivers the food")
        show("order    ", await demo.call(rider, "GET", f"/api/orders/{first}"))
        for status in ("PICKED_UP", "DELIVERED"):
            show(f"{status:9}", await demo.set_status(rider, first, status))

        print("4. The place is free again. The same rider, who can carry one order,")
        print("   accepts two orders at the same moment")
        orders = [await demo.create_ready_order() for _ in range(2)]
        both = [await demo.wait_for_offers(order_id) for order_id in orders]
        answers = await asyncio.gather(
            *(demo.accept(winner, offers[winner]) for offers in both)
        )
        for name, answer in zip("AB", answers, strict=True):
            show(f"rider {winner}, order {name}", answer)

        print("5. Another rider accepts the remaining order, and both are delivered")
        won = [answer.is_success for answer in answers].index(True)
        helper = (winner + 1) % RIDERS
        show(f"rider {helper}", await demo.accept(helper, both[1 - won][helper]))
        for actor, order_id in ((winner, orders[won]), (helper, orders[1 - won])):
            for status in ("PICKED_UP", "DELIVERED"):
                answer = await demo.set_status(demo.riders[actor], order_id, status)
                answer.raise_for_status()

    print(f"\nORDER_ID={first}    # the first order, for the SQL in docs/reference.md")


# Leaves the interesting part to the user.
async def prepare(demo: Demo) -> None:
    """Create an order and show its offers until Ctrl+C is pressed.

    Args:
        demo: Prepared demonstration.
    """
    await demo.create_actors(capacity=2)
    async with demo.pinging():
        for number, rider in enumerate(demo.riders):
            print(f"Rider {number}: rider_id={rider['id']}\n  token={rider['token']}")
        order_id = await demo.create_ready_order()
        print(f"\nORDER_ID={order_id}\n\nOffers appear below. Press Ctrl+C to stop.")
        shown: set[str] = set()
        while True:
            for number, rider in enumerate(demo.riders):
                for offer in await demo.get_offers(rider):
                    if offer["offer_id"] in shown:
                        continue
                    shown.add(offer["offer_id"])
                    ends_at = datetime.fromisoformat(offer["expires_at"])
                    seconds = (ends_at - datetime.now(UTC)).total_seconds()
                    print(
                        f"Rider {number}: offer_id={offer['offer_id']}  "
                        f"{seconds:.0f} seconds left"
                    )
            await asyncio.sleep(0.5)


# Defines the command line options.
def parse_arguments() -> argparse.Namespace:
    """Read the command and its options.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Watch riders compete for orders")
    parser.add_argument("command", choices=["run", "prepare"])
    parser.add_argument("--url", default="http://localhost:8000")
    return parser.parse_args()


# Runs the chosen command.
async def main() -> None:
    """Run the script, refusing to touch a production system."""
    arguments = parse_arguments()
    settings = get_settings()
    if settings.app_env == "production":
        sys.exit("Refusing to run: APP_ENV is production")
    async with httpx.AsyncClient(base_url=arguments.url, timeout=10) as http:
        try:
            demo = Demo(http, settings)
            await (run_everything if arguments.command == "run" else prepare)(demo)
        except httpx.ConnectError:
            sys.exit(f"The backend does not answer at {arguments.url}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped")
