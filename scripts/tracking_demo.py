"""Watch a delivery live during development.

The backend, the outbox publisher and the dispatch worker must be running. Then run
from the project root:

    uv run python -m scripts.tracking_demo run
    uv run python -m scripts.tracking_demo prepare

``run`` plays the customer, the restaurant and the rider, and prints what the
customer receives. ``prepare`` prints a curl command, so that you can be the customer
in another terminal. Both use only the public API and save their test data in the
development database.
"""

import argparse
import asyncio
import sys

import httpx

from app.core.config import get_settings
from scripts.acceptance_demo import Demo

STEPS = 4
STEP_SECONDS = 1


# Plays everyone except the customer.
async def deliver(demo: Demo, order_id: str) -> None:
    """Move an order from the payment to the door.

    Args:
        demo: Demonstration with one rider.
        order_id: Order that was just placed.
    """
    [rider] = demo.riders

    # Tells what is about to happen.
    async def announce(text: str) -> None:
        """Print a line and give the reader a moment.

        Args:
            text: What comes next.
        """
        await asyncio.sleep(STEP_SECONDS)
        print(f"\n>>> {text}", flush=True)

    # Moves the rider.
    async def ride() -> None:
        """Report several positions, each about 200 m from the last one."""
        for _ in range(STEPS):
            await asyncio.sleep(STEP_SECONDS)
            demo.place["lat"] = round(demo.place["lat"] + 0.002, 4)
            await demo.ping()

    await announce("The payment arrives")
    await demo.pay(order_id)
    for status in ("ACCEPTED", "READY"):
        await announce(f"The restaurant says {status}")
        answer = await demo.set_status(demo.restaurant, order_id, status)
        answer.raise_for_status()
    [offer_id] = await demo.wait_for_offers(order_id)
    await announce("The rider accepts the offer")
    (await demo.accept(0, offer_id)).raise_for_status()
    await announce("The rider goes to the restaurant")
    await ride()
    await announce("The rider picks the food up and goes to the customer")
    (await demo.set_status(rider, order_id, "PICKED_UP")).raise_for_status()
    await ride()
    await announce("The rider delivers the food")
    (await demo.set_status(rider, order_id, "DELIVERED")).raise_for_status()


# Plays the customer.
async def watch(http: httpx.AsyncClient, demo: Demo, order_id: str) -> None:
    """Print a stream exactly as it arrives, until the server ends it.

    Args:
        http: Client with the address of the backend.
        demo: Demonstration with the customer.
        order_id: Order to follow.
    """
    async with http.stream(
        "GET",
        f"/api/orders/{order_id}/track",
        headers={"Authorization": f"Bearer {demo.customer['token']}"},
        # Silence is normal in a stream. Heartbeats arrive every 15 seconds.
        timeout=httpx.Timeout(10, read=60),
    ) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            print(line, flush=True)
    print(">>> The server has closed the stream")


# Shows everything in one terminal.
async def run_everything(http: httpx.AsyncClient, demo: Demo, order_id: str) -> None:
    """Follow the order and deliver it at the same time.

    Args:
        http: Client with the address of the backend.
        demo: Prepared demonstration.
        order_id: Order that was just placed.
    """
    async with asyncio.TaskGroup() as group:
        group.create_task(watch(http, demo, order_id))
        group.create_task(deliver(demo, order_id))


# Leaves the watching to the user.
async def prepare(http: httpx.AsyncClient, demo: Demo, order_id: str) -> None:
    """Print the command for the customer, wait for them, then deliver.

    Args:
        http: Client with the address of the backend.
        demo: Prepared demonstration.
        order_id: Order that was just placed.
    """
    url = f"{str(http.base_url).rstrip('/')}/api/orders/{order_id}/track"
    print("Run this in another terminal:\n")
    print(f'curl -N -H "Authorization: Bearer {demo.customer["token"]}" \\\n  {url}\n')
    # input() would block the event loop, and with it the rider.
    await asyncio.to_thread(input, "Then press Enter here to start the delivery. ")
    await deliver(demo, order_id)
    print("\nThe stream in the other terminal has ended by itself.")


# Defines the command line options.
def parse_arguments() -> argparse.Namespace:
    """Read the command and its options.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Watch a delivery live")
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
            demo = Demo(http, settings, rider_count=1)
            await demo.create_actors(capacity=1)
            order_id = await demo.place_order()
            action = run_everything if arguments.command == "run" else prepare
            # Without a position every few seconds, the rider would go offline.
            async with demo.pinging():
                await action(http, demo, order_id)
        except httpx.ConnectError:
            sys.exit(f"The backend does not answer at {arguments.url}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped")
