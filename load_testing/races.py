"""Lets riders and restaurants compete on purpose while normal traffic is running."""

import asyncio
import random
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from typing import Any

import asyncpg

from load_testing.api import ACCEPT, REJECT, SET_STATUS, Api
from load_testing.checks import count_orders, find_violations
from load_testing.metrics import Recorder
from load_testing.monitor import Monitor
from load_testing.profiles import PROFILES, Profile, Stage
from load_testing.runner import Options, noticing_interrupts, open_bench, read_logs
from load_testing.site import Site
from load_testing.workload import Simulation

_PARALLEL = 3
# How long a restaurant can accept an order here. Two minutes would allow only a few
# rounds. The restaurants of the normal traffic answer within a second.
_ACCEPTANCE_SECONDS = 5


# Counts results and surprises of all races.
class RaceResults:
    """What happened in each kind of race.

    Attributes:
        counts: Per kind of race, how often each thing happened.
        surprises: Results that should be impossible.
    """

    # Starts empty.
    def __init__(self) -> None:
        """Create the counters."""
        self.counts: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.surprises: Counter[str] = Counter()

    # Notes a result and checks an expectation.
    def expect(self, condition: bool, message: str) -> None:
        """Count a surprise if a condition does not hold.

        Args:
            condition: What must be true.
            message: What went wrong otherwise.
        """
        if not condition:
            self.surprises[message] += 1


# Race 1: several riders want one order.
async def race_for_one_order(site: Site, results: RaceResults) -> None:
    """Let three riders accept the same order, each with two simultaneous requests.

    Exactly one rider may win. Both requests of the winner must succeed, because the
    second one is only a repetition.

    Args:
        site: Site with three riders.
        results: Where to count.
    """
    counts = results.counts["3 riders, 1 order, each request sent twice"]
    order_id = await site.make_ready_order()
    offers = (await site.wait_for_offers([order_id], _PARALLEL))[order_id]
    now = time.monotonic()
    answers = await asyncio.gather(
        *(site.accept_at(now, rider, offer) for rider, offer in offers * 2)
    )
    pairs = list(zip(answers[: len(offers)], answers[len(offers) :], strict=True))
    winners = [
        rider for (rider, _), pair in zip(offers, pairs, strict=True) if 200 in pair
    ]
    counts["rounds"] += 1
    counts["200"] += answers.count(200)
    counts["409"] += answers.count(409)
    counts["other answers"] += sum(a not in (200, 409) for a in answers)
    results.expect(len(winners) == 1, "an order did not have exactly one winner")
    results.expect(
        all(len(set(pair)) == 1 for pair in pairs),
        "two copies of a request got different answers",
    )
    for rider in winners[:1]:
        await site.deliver(rider, order_id)


# Race 2: one rider wants several orders, and a place becomes free meanwhile.
async def race_for_capacity(site: Site, results: RaceResults) -> None:
    """Let a rider with one place accept three orders at once, again and again.

    Afterwards the rider delivers and accepts the next order at the same moment. The
    acceptance may win or lose that race, but there may never be two active orders.

    Args:
        site: Site with one rider who can carry one order.
        results: Where to count.
    """
    counts = results.counts["1 rider with 1 place, 3 orders"]
    [rider] = site.riders
    orders = await asyncio.gather(*(site.make_ready_order() for _ in range(3)))
    waiting = set(orders)
    counts["rounds"] += 1
    carried: str | None = None
    while waiting or carried:
        offers = {
            offer["order_id"]: offer
            for offer in await site.api.list_offers(rider)
            if offer["order_id"] in waiting
        }
        if not offers and not carried:
            await asyncio.sleep(0.05)
            continue
        requests: list[Awaitable[Any]] = [
            site.api.accept(rider, offer["offer_id"]) for offer in offers.values()
        ]
        if carried:
            # Collecting comes first, delivering races against the acceptances.
            await site.api.set_status(rider, carried, "PICKED_UP")
            requests.append(site.api.set_status(rider, carried, "DELIVERED"))
        answers = await asyncio.gather(*requests)
        won = [
            order_id
            for order_id, answer in zip(offers, answers, strict=False)
            if answer is not None and answer.status == 200
        ]
        counts["200"] += len(won)
        counts["409"] += sum(
            a is not None and a.status == 409 for a in answers[: len(offers)]
        )
        if carried:
            counts["deliveries at the same moment"] += 1
            counts["place was free in time"] += bool(won)
        results.expect(len(won) <= 1, "a full rider got another order")
        waiting -= set(won)
        carried = won[0] if won else None


# Race 3: accepting at the very end of an offer.
async def race_against_expiry(
    site: Site, results: RaceResults, clock_difference: float
) -> None:
    """Accept offers within 50 ms before or after their deadline.

    At the same moment, the dispatch worker wakes up, expires the offers and looks
    for other riders. So this is also a race against a running dispatch.

    Args:
        site: Site with many riders.
        results: Where to count.
        clock_difference: Seconds that PostgreSQL's clock is ahead of ours.
    """
    counts = results.counts["accepting at the deadline, +/- 50 ms"]
    orders = await asyncio.gather(*(site.make_ready_order() for _ in range(5)))
    offers = await site.wait_for_offers(list(orders), 1)
    counts["rounds"] += 1
    attempts = []
    for order_id, asked in offers.items():
        rider, offer = asked[0]
        deadline = datetime.fromisoformat(offer["expires_at"]).timestamp()
        remaining = deadline - clock_difference - time.time()
        moment = time.monotonic() + remaining + random.uniform(-0.05, 0.05)
        attempts.append((order_id, rider, site.accept_at(moment, rider, offer)))
    answers = await asyncio.gather(*(attempt for _, _, attempt in attempts))
    for (order_id, rider, _), status in zip(attempts, answers, strict=True):
        counts[str(status)] += 1
        if status == 200:
            await site.deliver(rider, order_id)
            continue
        # The next round of offers must still bring the order to somebody.
        while True:
            again = await site.wait_for_offers([order_id], 1, seconds=60)
            other, offer = again[order_id][0]
            if await site.accept_at(0, other, offer) == 200:
                await site.deliver(other, order_id)
                counts["delivered by a later round"] += 1
                break


# Race 4: answering at the very end of the time to accept.
async def race_against_timeout(
    site: Site, results: RaceResults, clock_difference: float
) -> None:
    """Accept or reject orders within 50 ms before or after their deadline.

    Every answer is sent twice. At the same moment, the worker cancels the orders that
    are overdue. In the end, each order is either accepted, or cancelled with its money
    back. ``find_violations`` looks for double refunds.

    Args:
        site: Site with a restaurant.
        results: Where to count.
        clock_difference: Seconds that PostgreSQL's clock is ahead of ours.
    """
    counts = results.counts["restaurants answer at the deadline, +/- 50 ms"]
    api, restaurant = site.api, site.restaurant
    orders = await asyncio.gather(*(site.make_paid_order() for _ in range(6)))
    counts["rounds"] += 1

    # Reads an order.
    async def read(order_id: str) -> dict[str, Any]:
        """Return the order as its restaurant sees it.

        Args:
            order_id: The order.
        """
        answer = await api.get_order(restaurant, order_id)
        assert answer is not None and answer.status == 200
        return answer.json()

    # Plays the restaurant for one order.
    async def play(number: int, order_id: str) -> None:
        """Answer close to the deadline, and wait for the final state.

        Args:
            number: Even numbers accept, odd ones reject.
            order_id: The order.
        """
        order = await read(order_id)
        deadline = datetime.fromisoformat(order["acceptance_deadline"]).timestamp()
        remaining = deadline - clock_difference - time.time()
        await asyncio.sleep(remaining + random.uniform(-0.05, 0.05))
        is_accepting = number % 2 == 0
        answers = await asyncio.gather(
            *(
                api.set_status(restaurant, order_id, "ACCEPTED", expected=(409,))
                if is_accepting
                else api.reject(restaurant, order_id, expected=(409,))
                for _ in range(2)
            )
        )
        won = {answer is not None and answer.status == 200 for answer in answers}
        results.expect(len(won) == 1, "two copies of an answer got different results")
        # The refund follows a moment later.
        async with asyncio.timeout(30):
            while (order := await read(order_id))["payment_status"] not in (
                "REFUNDED",
                "SUCCEEDED",
            ) or order["status"] == "PLACED":
                await asyncio.sleep(0.1)
        if is_accepting and True in won:
            expected = ("ACCEPTED", None)
            counts["accepted in time"] += 1
        elif True in won:
            expected = ("CANCELLED", "RESTAURANT_REJECTED")
            counts["rejected in time"] += 1
        else:
            expected = ("CANCELLED", "RESTAURANT_ACCEPTANCE_TIMEOUT")
            counts["too late"] += 1
        results.expect(
            (order["status"], order["cancellation_reason"]) == expected,
            "an order did not end as its restaurant was told",
        )

    await asyncio.gather(*(play(*item) for item in enumerate(orders)))


# Runs all races beside normal traffic.
async def run_races(options: Options, seconds: float) -> dict[str, Any]:
    """Repeat every race until the time is over, while other orders are delivered.

    Args:
        options: How to run. Three riders are asked at the same time.
        seconds: How long to start new rounds.
    """
    base = PROFILES["peak"]
    profile: Profile = base.replace(stages=(Stage("traffic", seconds, 3, 300, 50),))
    options = replace(
        options,
        settings=dict(options.settings)
        | {
            "dispatch_offer_batch_size": _PARALLEL,
            "restaurant_acceptance_timeout_seconds": _ACCEPTANCE_SECONDS,
        },
    )
    # The races have a client of their own, so their conflicts are counted apart.
    traffic, contest, results = Recorder(), Recorder(), RaceResults()
    contest.stage = "races"
    with noticing_interrupts() as stop:
        async with open_bench("races", options) as bench:
            secret = bench.settings.payment_webhook_secret
            api = Api(options.base_url, secret, traffic, options.max_in_flight)
            race_api = Api(options.base_url, secret, contest, options.max_in_flight)
            simulation = Simulation(profile, api, options.seed)
            await simulation.prepare(bench.database)
            difference = await _measure_clock_difference(bench.database)

            type Race = Callable[[Site], Awaitable[None]]
            races: list[tuple[int, int, Race]] = [
                (3, 3, lambda site: race_for_one_order(site, results)),
                (3, 3, lambda site: race_for_one_order(site, results)),
                (1, 1, lambda site: race_for_capacity(site, results)),
                (1, 1, lambda site: race_for_capacity(site, results)),
                (15, 3, lambda site: race_against_expiry(site, results, difference)),
                (15, 3, lambda site: race_against_expiry(site, results, difference)),
                (1, 1, lambda site: race_against_timeout(site, results, difference)),
                (1, 1, lambda site: race_against_timeout(site, results, difference)),
            ]
            monitor = Monitor(
                bench.monitor_database, bench.redis, bench.settings, dict, dict
            )
            watching = asyncio.create_task(monitor.run())
            end = time.monotonic() + seconds

            # Repeats one race at a site of its own.
            async def repeat(
                number: int, riders: int, capacity: int, race: Race
            ) -> None:
                """Create a site and run rounds there until the time is over.

                Args:
                    number: Number of the site.
                    riders: Number of riders.
                    capacity: Most orders per rider.
                    race: Function that plays one round.
                """
                site = Site(race_api, number)
                await site.create(riders, capacity)
                async with site.staying_online():
                    while time.monotonic() < end and not stop.is_set():
                        await race(site)

            try:
                simulation.start()
                traffic.stage = "traffic"
                await simulation.set_stage(profile.stages[0])
                await asyncio.gather(
                    *(repeat(number, *race) for number, race in enumerate(races))
                )
                await simulation.drain(profile.drain_seconds)
                violations = await find_violations(bench.database)
                orders = await count_orders(bench.database)
            finally:
                await simulation.stop()
                race_api.pool.close()
                watching.cancel()
                await asyncio.gather(watching, return_exceptions=True)
            log_directory = bench.services.log_directory
    conflicts = contest.summary("races", seconds)["requests"]
    return {
        "seconds": seconds,
        "races": {name: dict(counts) for name, counts in results.counts.items()},
        "surprises": dict(results.surprises),
        "race_requests": {
            name: conflicts[name] for name in (ACCEPT, SET_STATUS, REJECT)
        },
        "traffic_requests": traffic.summary("traffic", seconds)["requests"],
        "orders": orders,
        "correctness": {
            "checks_during_the_test": monitor.checks,
            "violations_during_the_test": monitor.violations,
            "violations_at_the_end": violations,
            "violations_seen_by_clients": dict(simulation.violations),
        },
        "logs": read_logs(log_directory),
    }


# Compares the clocks of the computer and of the container.
async def _measure_clock_difference(database: asyncpg.Connection) -> float:
    """Return by how many seconds PostgreSQL's clock is ahead of ours.

    Args:
        database: Direct connection to the load test database.
    """
    before = time.time()
    theirs = await database.fetchval(
        "SELECT extract(epoch FROM clock_timestamp())::float"
    )
    return theirs - (before + time.time()) / 2
