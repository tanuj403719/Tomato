"""Measures each endpoint alone, before all of them are used together."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from load_testing import api as names
from load_testing.api import Account, Api, new_key
from load_testing.checks import find_violations
from load_testing.metrics import Recorder
from load_testing.runner import Options, noticing_interrupts, open_bench
from load_testing.seeding import Progress, SeedOrder, plan_orders, seed_orders

_PLACE = {"lat": 28.6, "lng": 77.05}
_SECONDS = 3
# Alone, and with as many clients as the computer has cores.
_CLIENTS = (1, 8)
# More than any endpoint can use up in the time.
_PREPARED = 6000
_STREAMS = 200

type Action = Callable[[int], Awaitable[object]]


# Sends one kind of request again and again.
async def _measure(clients: int, action: Action, first: int) -> tuple[int, float]:
    """Let some clients repeat an action, each waiting for its own answers.

    This is a closed loop on purpose. It finds out how fast an endpoint can be. How
    it behaves with a given load is the task of the profiles.

    Args:
        clients: Number of clients at the same time.
        action: Sends one request. It gets a number that is never used twice.
        first: First unused number.

    Returns:
        The next unused number and the duration in seconds.
    """
    numbers = iter(range(first, _PREPARED))
    started_at = time.monotonic()
    used = first

    # Plays one client.
    async def repeat() -> None:
        """Send requests until the time is over or nothing is left."""
        nonlocal used
        for number in numbers:
            used = max(used, number + 1)
            await action(number)
            if time.monotonic() - started_at > _SECONDS:
                return

    await asyncio.gather(*(repeat() for _ in range(clients)))
    return used, time.monotonic() - started_at


# Opens many streams at nearly the same time.
async def _measure_streams(api: Api, watched: list[tuple[Account, str]]) -> float:
    """Open streams with 20 clients at a time, then close all of them.

    Args:
        api: Client for the backend.
        watched: Customers and their orders.

    Returns:
        The duration of the opening in seconds.
    """
    limit = asyncio.Semaphore(20)
    connections = []

    # Opens one stream.
    async def follow(customer: Account, order_id: str) -> None:
        """Wait for the snapshot and keep the stream open.

        Args:
            customer: Customer of the order.
            order_id: The order.
        """
        async with limit:
            connection, _ = await api.open_stream(
                customer, order_id, lambda name, data: None
            )
        connections.append(connection)

    started_at = time.monotonic()
    await asyncio.gather(*(follow(*item) for item in watched))
    duration = time.monotonic() - started_at
    for connection in connections:
        if connection is not None:
            connection.close()
    return duration


# Measures all endpoints.
async def run_endpoints(options: Options) -> dict[str, Any]:
    """Prepare orders in every state and measure one endpoint after another.

    Args:
        options: How to run.
    """
    recorder = Recorder()
    with noticing_interrupts() as stop:
        async with open_bench("endpoints", options) as bench:
            # Dispatch would work on the prepared orders at the same time.
            for name in bench.services.names:
                if name != "api":
                    bench.services.stop(name)
            api = Api(
                options.base_url,
                bench.settings.payment_webhook_secret,
                recorder,
                options.max_in_flight,
            )
            actors = await api.create_actors(_PREPARED // 2, 50, 500, _PLACE, 3)
            riders, restaurants, customers = (
                [Account.from_credentials(item) for item in actors[role]]
                for role in ("riders", "restaurants", "customers")
            )
            accounts = {a.id: a for a in [*riders, *restaurants, *customers]}

            # Prepares orders and finds the accounts of their people.
            async def prepare(progress: Progress, count: int) -> list[SeedOrder]:
                """Save orders in one state.

                Args:
                    progress: How far they are.
                    count: How many.
                """
                orders = plan_orders(
                    count,
                    [a.id for a in customers],  # type: ignore[misc]
                    [a.id for a in restaurants],  # type: ignore[misc]
                    [a.id for a in riders],  # type: ignore[misc]
                )
                await seed_orders(bench.database, orders, progress)
                return orders

            unpaid = await prepare(Progress.PLACED, _PREPARED)
            paid = await prepare(Progress.PAID, _PREPARED)
            # At most two per rider: with a third one, nobody could accept.
            offered = await prepare(Progress.OFFERED, _PREPARED)
            await bench.database.execute("ANALYZE")
            for rider in riders:
                await api.send_location(rider, **_as_position(_PLACE))

            actions: dict[str, Action] = {
                names.CREATE_ORDER: lambda n: api.place_order(
                    customers[n % len(customers)],
                    restaurants[n % len(restaurants)],
                    _PLACE,
                    new_key(),
                ),
                names.PAY: lambda n: api.pay(str(unpaid[n].id)),
                names.SET_STATUS: lambda n: api.set_status(
                    accounts[str(paid[n].restaurant_id)], str(paid[n].id), "ACCEPTED"
                ),
                names.SEND_LOCATION: lambda n: api.send_location(
                    riders[n % len(riders)], 28.6 + n % 100 / 10_000, 77.05
                ),
                names.LIST_OFFERS: lambda n: api.list_offers(riders[n % len(riders)]),
                names.GET_ORDER: lambda n: api.get_order(
                    accounts[str(paid[n].customer_id)], str(paid[n].id)
                ),
                names.ACCEPT: lambda n: api.accept(
                    accounts[str(offered[n].rider_id)], str(offered[n].offer_id)
                ),
            }
            stages: dict[str, dict[str, Any]] = {}
            for clients in _CLIENTS:
                stages[f"{clients} at a time"] = {}
            for operation, action in actions.items():
                first = 0
                for clients in _CLIENTS:
                    if stop.is_set():
                        break
                    stage = f"{clients} at a time"
                    recorder.stage = f"{stage}: {operation}"
                    first, seconds = await _measure(clients, action, first)
                    summary = recorder.summary(recorder.stage, seconds)
                    stages[stage] |= summary["requests"]

            recorder.stage = "streams"
            on_the_way = await prepare(Progress.PICKED_UP, _STREAMS)
            seconds = await _measure_streams(
                api, [(accounts[str(o.customer_id)], str(o.id)) for o in on_the_way]
            )
            stages["20 at a time"] = recorder.summary("streams", seconds)["requests"]
            api.pool.close()
            violations = await find_violations(bench.database)
    return {
        "seconds_per_measurement": _SECONDS,
        "stages": stages,
        "violations_at_the_end": violations,
    }


# Renames the coordinates.
def _as_position(place: dict[str, float]) -> dict[str, float]:
    """Return a place as arguments for ``Api.send_location``.

    Args:
        place: Values ``lat`` and ``lng``.
    """
    return {"latitude": place["lat"], "longitude": place["lng"]}
