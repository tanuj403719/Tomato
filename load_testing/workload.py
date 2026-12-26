"""Simulates the people who use Tomato Live.

Load arrives in an **open loop**: orders and locations follow a clock and do not wait
for earlier answers, exactly as in reality. In a closed loop, a slow backend would
receive fewer requests and look healthier than it is.

If work cannot be started on time, it is counted as delayed or dropped. The offered
load never shrinks silently.
"""

import asyncio
import math
import random
import time
from collections import defaultdict, deque
from collections.abc import Coroutine
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import asyncpg

from load_testing.api import Account, Api, new_key
from load_testing.http_client import Connection, Response
from load_testing.metrics import Recorder
from load_testing.profiles import Profile, Stage
from load_testing.seeding import Progress, plan_orders, seed_orders

# Middle of each district of the simulated city, about 8 km apart.
_CITY = (28.60, 77.05)
_DISTRICTS = tuple(
    {"lat": _CITY[0] + row * 0.072, "lng": _CITY[1] + column * 0.082}
    for row in range(2)
    for column in range(3)
)
_KM_PER_DEGREE = 111.3
# Riders stay within this distance of a restaurant, well inside the search radius.
_RIDER_RADIUS_KM = 2.5
# About 25 km/h.
_KM_PER_PING = 0.035
_LONGEST_PAUSE_SECONDS = 4

LOCATION_LATENCY = "location sent until the customer has it"
SCHEDULE_DELAY = "start later than scheduled"


# Picks a point around another one.
def random_point(
    chance: random.Random, latitude: float, longitude: float, radius_km: float
) -> tuple[float, float]:
    """Return a random point within a distance.

    Args:
        chance: Source of random numbers.
        latitude: Middle, degrees north.
        longitude: Middle, degrees east.
        radius_km: Largest distance.
    """
    # Without the square root, points would crowd in the middle.
    distance = radius_km * math.sqrt(chance.random())
    angle = chance.uniform(0, 2 * math.pi)
    return (
        latitude + distance * math.cos(angle) / _KM_PER_DEGREE,
        longitude
        + distance
        * math.sin(angle)
        / (_KM_PER_DEGREE * math.cos(math.radians(latitude))),
    )


# Describes a restaurant with its place.
@dataclass(frozen=True, slots=True)
class Restaurant:
    """A restaurant.

    Attributes:
        account: Its token.
        latitude: Degrees north.
        longitude: Degrees east.
    """

    account: Account
    latitude: float
    longitude: float


# Describes a rider during the simulation.
@dataclass(slots=True, eq=False)
class Rider:
    """What the phone of a rider knows.

    Attributes:
        account: The token.
        latitude: Current position.
        longitude: Current position.
        orders: Orders the rider is carrying.
        known_offers: Offers that were seen before.
        is_busy: Whether the last round of requests is still running.
        sent: Latest stored locations: time of the server, number, time when it
            was sent.
        sent_count: Number of stored locations.
    """

    account: Account
    latitude: float
    longitude: float
    orders: set[str] = field(default_factory=set)
    known_offers: set[str] = field(default_factory=set)
    is_busy: bool = False
    sent: deque[tuple[str, int, float]] = field(
        default_factory=lambda: deque(maxlen=20)
    )
    sent_count: int = 0


# Describes an order during the simulation.
@dataclass(slots=True, eq=False)
class Order:
    """What the harness knows about one order of the workload.

    Attributes:
        customer: Who ordered.
        restaurant: Who cooks.
        id: ID given by the backend.
        reached: Steps that the backend confirmed.
        is_failed: Whether the simulation had to give up.
        is_done: Set at the end, whatever it is.
    """

    customer: Account
    restaurant: Restaurant
    id: str = ""
    reached: set[str] = field(default_factory=set)
    is_failed: bool = False
    is_done: asyncio.Event = field(default_factory=asyncio.Event)


# Follows one order as a customer.
class Follower:
    """An open stream, and what arrives in it.

    Attributes:
        is_open: Whether the stream is working at this moment.
    """

    # Stores what to follow.
    def __init__(self, simulation: "Simulation", customer: Account, order_id: str):
        """Create a follower that is not connected yet.

        Args:
            simulation: Simulation it belongs to.
            customer: Customer of the order.
            order_id: The order.
        """
        self.is_open = False
        self._simulation = simulation
        self._customer = customer
        self._order_id = order_id
        self._connection: Connection | None = None
        self._is_leaving = False
        self._is_reconnecting = False
        # Number of the last location seen in this connection.
        self.last_number: int | None = None
        self._has_snapshot = False
        self._has_ended = False

    # Stays connected until the order is delivered.
    async def run(self) -> None:
        """Open the stream, and open it again whenever it breaks."""
        recorder = self._simulation.recorder
        failures = 0
        is_first = True
        while not self._has_ended and not self._is_leaving:
            self._has_snapshot = False
            self.last_number = None
            connection, end = await self._simulation.api.open_stream(
                self._customer, self._order_id, self._handle
            )
            if connection is None or end is None:
                failures += 1
                recorder.count("streams: attempts that failed")
                await asyncio.sleep(min(0.25 * 2**failures, 5))
                continue
            recorder.count("streams: opened")
            if not is_first:
                recorder.count("streams: reconnected")
            is_first, failures = False, 0
            self._connection = connection
            self.is_open = True
            self._simulation.open_streams += 1
            try:
                await end
                if not self._has_ended:
                    recorder.count("streams: ended by the server before delivery")
            except ConnectionError:
                if not self._is_leaving and not self._is_reconnecting:
                    recorder.count("streams: broken unexpectedly")
            finally:
                self.is_open = False
                self._is_reconnecting = False
                self._simulation.open_streams -= 1
                connection.close()

    # Loses the connection, as a phone does in a tunnel.
    def reconnect(self) -> None:
        """Close the connection. ``run`` opens a new one."""
        if self._connection is not None and self.is_open:
            self._simulation.recorder.count("streams: closed by the customer")
            self._is_reconnecting = True
            self._connection.close()

    # Stops following.
    def leave(self) -> None:
        """Close the stream for good."""
        self._is_leaving = True
        if self._connection is not None:
            self._connection.close()

    # Looks at an event.
    def _handle(self, name: str, data: Any) -> None:
        """Count an event and compare it with what should be visible.

        Args:
            name: Type of the event.
            data: Its content.
        """
        simulation = self._simulation
        now = time.perf_counter()
        simulation.recorder.count(f"events: {name}")
        if name in ("snapshot", "tracking_update"):
            if data["order_id"] != self._order_id:
                simulation.report_violation("stream shows another order")
            location = data["rider_location"]
            if location is not None:
                simulation.note_location(
                    self,
                    data["rider_id"],
                    location["recorded_at"],
                    now,
                    is_update=self._has_snapshot,
                )
            self._has_snapshot = True
        elif name == "completed":
            self._has_ended = True
            if data["rider_location"] is not None:
                simulation.report_violation("delivered order shows a rider position")


# Runs all people of a test.
class Simulation:
    """Customers, restaurants and riders who act independently of each other.

    Attributes:
        api: Sends the requests.
        recorder: Collects the results.
        orders: Orders of the workload by ID, also finished ones.
        open_streams: Number of streams that work at this moment.
        violations: Observations that must never happen, and how often they did.
        stage: Current load.
    """

    # Stores the plan.
    def __init__(self, profile: Profile, api: Api, seed: int) -> None:
        """Create the simulation. Nothing is sent before ``prepare``.

        Args:
            profile: What to simulate.
            api: Client for the backend.
            seed: Start of the random numbers. The same seed gives the same plan.
        """
        self.api = api
        self.recorder: Recorder = api.recorder
        self.orders: dict[str, Order] = {}
        self.open_streams = 0
        self.violations: defaultdict[str, int] = defaultdict(int)
        self.stage: Stage = profile.stages[0]
        self._profile = profile
        self._chance = random.Random(seed)
        self._riders: list[Rider] = []
        self._riders_by_id: dict[str, Rider] = {}
        self._restaurants: list[Restaurant] = []
        self._customers: list[Account] = []
        self._followers: list[Follower] = []
        self._standing: list[tuple[Account, str]] = []
        # Locations that a customer saw before the rider got the confirmation.
        self._early: defaultdict[tuple[str, str], list[tuple[Follower, float]]] = (
            defaultdict(list)
        )
        self._tasks: set[asyncio.Task[None]] = set()
        self._arrivals: asyncio.Task[None] | None = None
        self._accepts_orders = True
        # Orders of the workload that are neither delivered nor given up.
        self.unfinished = 0

    # --- Preparation ---

    # Creates everybody.
    async def prepare(self, database: asyncpg.Connection) -> None:
        """Create the actors, and the deliveries that last for the whole test.

        Args:
            database: Direct connection to the load test database.
        """
        profile, peak = self._profile, self._profile.peak
        actors: defaultdict[str, list[dict]] = defaultdict(list)
        # Splits a number as evenly as possible.
        shares = [
            [
                (total + position) // len(_DISTRICTS)
                for position in range(len(_DISTRICTS))
            ]
            for total in (peak.riders, profile.restaurants, profile.customers)
        ]
        for district, riders, restaurants, customers in zip(
            _DISTRICTS, *shares, strict=True
        ):
            answer = await self.api.create_actors(
                riders, max(restaurants, 1), customers, district, profile.rider_capacity
            )
            for role, credentials in answer.items():
                actors[role] += credentials

        rows = await database.fetch("SELECT id, latitude, longitude FROM restaurants")
        places = {str(row["id"]): (row["latitude"], row["longitude"]) for row in rows}
        self._restaurants = [
            Restaurant(Account.from_credentials(item), *places[item["id"]])
            for item in actors["restaurants"]
        ]
        self._customers = [
            Account.from_credentials(item) for item in actors["customers"]
        ]
        for item in actors["riders"]:
            home = self._chance.choice(self._restaurants)
            position = random_point(
                self._chance, home.latitude, home.longitude, _RIDER_RADIUS_KM
            )
            self._riders.append(Rider(Account.from_credentials(item), *position))
        # Later stages may use only some riders. They should come from everywhere.
        self._chance.shuffle(self._riders)
        self._riders_by_id = {rider.account.id: rider for rider in self._riders}
        await self._prepare_standing_deliveries(database)

    # Creates deliveries that never end during the test.
    async def _prepare_standing_deliveries(self, database: asyncpg.Connection) -> None:
        """Save orders that are on their way, for the customers who follow them.

        In reality, a delivery takes about half an hour, so many customers wait at
        the same time. With shortened deliveries, there would be far fewer streams.

        Args:
            database: Direct connection to the load test database.
        """
        count = self._profile.peak.streams
        if not count:
            return
        # One place of each rider stays free for new orders. The first deliveries, which
        # are followed from the first stage on, belong to the riders who come first.
        places = max(self._profile.rider_capacity - 1, 1)
        carriers = self._riders[: math.ceil(count / places)]
        planned = plan_orders(
            count,
            [account.id for account in self._customers],  # type: ignore[misc]
            [restaurant.account.id for restaurant in self._restaurants],  # type: ignore[misc]
            [rider.account.id for rider in carriers],  # type: ignore[misc]
        )
        await seed_orders(database, planned, Progress.PICKED_UP)
        customers = {account.id: account for account in self._customers}
        for order in planned:
            self._standing.append((customers[str(order.customer_id)], str(order.id)))
            self._riders_by_id[str(order.rider_id)].orders.add(str(order.id))

    # --- Running ---

    # Starts everybody.
    def start(self) -> None:
        """Let riders and followers begin. Orders arrive after ``set_stage``."""
        self._spawn(self._run_riders())
        self._spawn(self._run_reconnects())

    # Changes the load.
    async def set_stage(self, stage: Stage) -> None:
        """Continue with the load of another stage.

        Args:
            stage: New load.
        """
        self.stage = stage
        # Otherwise the new rate would start only after the next arrival.
        if self._arrivals is not None:
            self._arrivals.cancel()
        self._arrivals = self._spawn(self._run_arrivals())
        for follower in self._followers[stage.streams :]:
            follower.leave()
        del self._followers[stage.streams :]
        while len(self._followers) < min(stage.streams, len(self._standing)):
            follower = Follower(self, *self._standing[len(self._followers)])
            self._followers.append(follower)
            self._spawn(follower.run())
            # Customers do not all arrive in the same millisecond.
            await asyncio.sleep(0.002)

    # Waits for the open orders.
    async def drain(self, seconds: float) -> float:
        """Accept no new orders, and wait until the others are finished.

        Riders continue as before, so that everything can be delivered.

        Args:
            seconds: Longest time to wait.

        Returns:
            How long it took.
        """
        self._accepts_orders = False
        started_at = time.monotonic()
        while self.unfinished and time.monotonic() - started_at < seconds:
            await asyncio.sleep(0.1)
        return time.monotonic() - started_at

    # Ends the simulation.
    async def stop(self) -> None:
        """Close all streams and end all tasks."""
        self._accepts_orders = False
        for follower in self._followers:
            follower.leave()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.api.pool.close()

    # Remembers something that must never happen.
    def report_violation(self, name: str) -> None:
        """Count a broken guarantee.

        Args:
            name: What happened.
        """
        self.violations[name] += 1

    # Starts a task that nobody waits for.
    def _spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Run something in the background until the simulation stops.

        Args:
            work: What to run.

        Returns:
            The task, in case it must end earlier.
        """
        task = asyncio.create_task(work)
        # asyncio keeps only weak references, so a task could disappear.
        self._tasks.add(task)
        task.add_done_callback(self._finish_task)
        return task

    # Notices mistakes in the harness.
    def _finish_task(self, task: asyncio.Task[None]) -> None:
        """Forget a finished task, and report an error inside it.

        Args:
            task: Task that has ended.
        """
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self.recorder.count(f"harness errors: {error!r}"[:120])

    # Waits for a planned moment.
    async def _wait_until(self, due_at: float) -> None:
        """Sleep until a time of ``time.perf_counter()`` and record the delay.

        Args:
            due_at: Planned moment.
        """
        remaining = due_at - time.perf_counter()
        if remaining > 0:
            await asyncio.sleep(remaining)
        delay = max(time.perf_counter() - due_at, 0) * 1000
        self.recorder.add_duration(SCHEDULE_DELAY, delay)

    # Lets riders send their location in turn.
    async def _run_riders(self) -> None:
        """Start a round of requests for each rider every few seconds, forever.

        The riders are spread evenly over the interval, as in reality.
        """
        due_at = time.perf_counter()
        position = 0
        while True:
            count = max(self.stage.riders, 1)
            position = (position + 1) % count
            due_at += self._profile.ping_seconds / count
            await self._wait_until(due_at)
            if self.stage.riders == 0:
                continue
            rider = self._riders[position]
            self.recorder.count("locations: planned")
            if rider.is_busy or not self.api.has_room:
                self.recorder.count("locations: dropped, system too slow")
                continue
            self._spawn(self._act_as_rider(rider))

    # Lets customers arrive.
    async def _run_arrivals(self) -> None:
        """Start new orders at random moments with the configured average rate.

        The gaps follow the exponential distribution. That is how independent
        customers arrive: sometimes several at once, sometimes nobody.
        """
        due_at = time.perf_counter()
        rate = self.stage.orders_per_second
        while self._accepts_orders and rate > 0:
            due_at += self._chance.expovariate(rate)
            await self._wait_until(due_at)
            if not self._accepts_orders:
                return
            self.recorder.count("orders: planned")
            if not self.api.has_room:
                self.recorder.count("orders: dropped, system too slow")
                continue
            self._spawn(self._run_order())

    # Interrupts streams now and then.
    async def _run_reconnects(self) -> None:
        """Let customers lose and reopen their streams, forever."""
        while True:
            await asyncio.sleep(1)
            chance = self._profile.reconnects_per_minute / 60
            for follower in self._followers:
                if self._chance.random() < chance:
                    follower.reconnect()

    # --- Customers and restaurants ---

    # Repeats a request that got no useful answer.
    async def _insist(self, send: Any) -> Response | None:
        """Send a request again after a technical failure, as an app would.

        Every attempt is recorded. The backend must handle a repetition.

        Args:
            send: Function without arguments that sends the request.

        Returns:
            The first useful answer, or None if all attempts failed.
        """
        for attempt in range(self._profile.attempts):
            response = await send()
            if response is not None and response.status < 500:
                return response
            self.recorder.count("requests repeated after a failure")
            await asyncio.sleep(min(0.25 * 2**attempt, _LONGEST_PAUSE_SECONDS))
        return None

    # Decides by chance.
    def _happens(self, share: float) -> bool:
        """Return True in the given share of all cases.

        Args:
            share: Between 0 and 1.
        """
        return self._chance.random() < share

    # Waits for a random time.
    async def _take_time(self, limits: tuple[float, float]) -> None:
        """Sleep for a random time.

        Args:
            limits: Shortest and longest time in seconds.
        """
        await asyncio.sleep(self._chance.uniform(*limits))

    # Plays an order until it is ready.
    async def _run_order(self) -> None:
        """Place an order, pay for it, follow it, and prepare the food.

        The delivery is played by the rider who accepts.
        """
        order = Order(
            self._chance.choice(self._customers), self._chance.choice(self._restaurants)
        )
        self.unfinished += 1
        try:
            if not await self._place(order):
                return
            self.orders[order.id] = order
            follower = Follower(self, order.customer, order.id)
            following = asyncio.create_task(follower.run())
            try:
                if await self._prepare_food(order):
                    # Now the riders are in charge.
                    await order.is_done.wait()
                    await self._wait_for_end(following)
            finally:
                follower.leave()
                following.cancel()
                await asyncio.gather(following, return_exceptions=True)
        finally:
            self.unfinished -= 1

    # Creates the order.
    async def _place(self, order: Order) -> bool:
        """Send the order, sometimes twice.

        Args:
            order: Order without an ID.

        Returns:
            Whether it exists now.
        """
        latitude, longitude = random_point(
            self._chance, order.restaurant.latitude, order.restaurant.longitude, 4
        )
        place = {"lat": round(latitude, 6), "lng": round(longitude, 6)}
        key = new_key()

        # The same request each time.
        async def send() -> Response | None:
            """Send the order with its key."""
            return await self.api.place_order(
                order.customer, order.restaurant.account, place, key
            )

        copies = 2 if self._happens(self._profile.repeated_requests) else 1
        answers = await asyncio.gather(*(self._insist(send) for _ in range(copies)))
        ids = {
            answer.json()["id"]
            for answer in answers
            if answer is not None and answer.status in (200, 201)
        }
        if len(ids) > 1:
            self.report_violation("one key created two orders")
        if not ids:
            self.recorder.count("orders: could not be created")
            return False
        order.id = ids.pop()
        self.recorder.count("orders: created")
        return True

    # Pays and cooks.
    async def _prepare_food(self, order: Order) -> bool:
        """Bring an order to READY.

        Args:
            order: Order that was created.

        Returns:
            Whether everything worked.
        """
        recorder, profile = self.recorder, self._profile
        await self._take_time((0.2, 1))
        if self._happens(profile.foreign_requests):
            await self._look_as_stranger(order)
        copies = 2 if self._happens(profile.repeated_requests) else 1
        answers = await asyncio.gather(
            *(self._insist(lambda: self.api.pay(order.id)) for _ in range(copies))
        )
        results = [
            answer.json()["status"]
            for answer in answers
            if answer is not None and answer.status == 200
        ]
        if results.count("processed") > 1:
            self.report_violation("one payment was applied twice")
        if not results:
            return self._give_up(order, "payment")
        order.reached.add("paid")
        recorder.count("orders: paid")
        await self.api.get_order(order.customer, order.id)

        for status, pause in (
            ("ACCEPTED", (0.2, 1)),
            ("READY", profile.preparation_seconds),
        ):
            await self._take_time(pause)
            answer = await self._insist(
                lambda status=status: self.api.set_status(
                    order.restaurant.account, order.id, status
                )
            )
            if answer is None or answer.status != 200:
                return self._give_up(order, status)
            order.reached.add(status)
        recorder.count("orders: ready")
        return True

    # Notes that an order cannot continue.
    def _give_up(self, order: Order, step: str) -> bool:
        """End an order that failed for a technical reason. Always False.

        Args:
            order: The order.
            step: What did not work.
        """
        order.is_failed = True
        order.is_done.set()
        self.recorder.count(f"orders: failed at {step}")
        return False

    # Checks that strangers see nothing.
    async def _look_as_stranger(self, order: Order) -> None:
        """Ask for an order as another customer. The answer must be 403.

        Args:
            order: Order of somebody else.
        """
        stranger = self._chance.choice(self._customers)
        if stranger.id == order.customer.id:
            return
        answer = await self.api.get_order(stranger, order.id, expected=(403,))
        connection, _ = await self.api.open_stream(
            stranger, order.id, lambda name, data: None, expected=(403,)
        )
        self.recorder.count("strangers: tried")
        if connection is not None:
            connection.close()
            self.report_violation("a stranger could follow an order")
        if answer is not None and answer.status == 200:
            self.report_violation("a stranger could read an order")

    # Waits for the last event.
    async def _wait_for_end(self, following: asyncio.Task[None]) -> None:
        """Give the stream time to report the delivery.

        Args:
            following: Task that follows the order.
        """
        started_at = time.perf_counter()
        # More than the refresh interval, so a lost notification is no failure.
        done, _ = await asyncio.wait([following], timeout=8)
        if done:
            self.recorder.count("streams: told about the delivery")
            self.recorder.add_duration(
                "delivery confirmed until the customer knows",
                (time.perf_counter() - started_at) * 1000,
            )
        else:
            self.recorder.count("streams: delivery not reported in time")

    # --- Riders ---

    # Plays one round of a rider's phone.
    async def _act_as_rider(self, rider: Rider) -> None:
        """Move, report the location, and look for offers.

        Args:
            rider: The rider.
        """
        rider.is_busy = True
        try:
            rider.latitude, rider.longitude = random_point(
                self._chance, rider.latitude, rider.longitude, _KM_PER_PING
            )
            sent_at = time.perf_counter()
            answer = await self.api.send_location(
                rider.account, rider.latitude, rider.longitude
            )
            if answer is not None and answer.status == 200:
                self.recorder.count("locations: stored")
                if rider.orders:
                    self._note_stored(rider, answer.json()["recorded_at"], sent_at)
            # A full rider cannot accept anything, so the phone does not ask.
            if len(rider.orders) >= self._profile.rider_capacity:
                return
            for offer in await self.api.list_offers(rider.account):
                if offer["offer_id"] not in rider.known_offers:
                    rider.known_offers.add(offer["offer_id"])
                    self._spawn(self._consider(rider, offer))
        finally:
            rider.is_busy = False

    # Lets a rider decide.
    async def _consider(self, rider: Rider, offer: dict[str, Any]) -> None:
        """Think about an offer, then accept or ignore it.

        Args:
            rider: The rider.
            offer: Offer as received.
        """
        recorder, offer_id = self.recorder, offer["offer_id"]
        recorder.count("offers: seen")
        order = self.orders.get(offer["order_id"])
        if order is None:
            return
        if self._happens(self._profile.ignored_offers):
            recorder.count("offers: ignored")
            # Some riders look at their phone too late.
            if self._happens(0.5):
                await asyncio.sleep(self._offer_seconds(offer) + 0.5)
                answer = await self.api.accept(rider.account, offer_id)
                recorder.count("offers: answered too late")
                if answer is not None and answer.status == 200:
                    self.report_violation("an expired offer was accepted")
            return

        await self._take_time(self._profile.answer_seconds)

        # The same request each time.
        async def send() -> Response | None:
            """Accept the offer."""
            return await self.api.accept(rider.account, offer_id)

        copies = 2 if self._happens(self._profile.repeated_requests) else 1
        answers = await asyncio.gather(*(self._insist(send) for _ in range(copies)))
        statuses = {None if answer is None else answer.status for answer in answers}
        if 200 not in statuses:
            recorder.count("offers: not won")
            return
        # A copy without an answer, or with 503, is a failure but no contradiction.
        if 409 in statuses:
            self.report_violation("a repeated acceptance got another answer")
        rider.orders.add(order.id)
        order.reached.add("assigned")
        recorder.count("orders: assigned")
        await self._deliver(rider, order)

    # Reads how long an offer lasts.
    @staticmethod
    def _offer_seconds(offer: dict[str, Any]) -> float:
        """Return the complete duration of an offer.

        Args:
            offer: Offer as received.
        """
        start, end = (
            datetime.fromisoformat(offer[name]) for name in ("offered_at", "expires_at")
        )
        return (end - start).total_seconds()

    # Brings the food.
    async def _deliver(self, rider: Rider, order: Order) -> None:
        """Pick an order up and deliver it.

        Args:
            rider: Rider who won the order.
            order: The order.
        """
        for status, pause in (
            ("PICKED_UP", self._profile.pickup_seconds),
            ("DELIVERED", self._profile.delivery_seconds),
        ):
            await self._take_time(pause)
            answer = await self._insist(
                lambda status=status: self.api.set_status(
                    rider.account, order.id, status
                )
            )
            if answer is None or answer.status != 200:
                self._give_up(order, status)
                return
            order.reached.add(status)
        rider.orders.discard(order.id)
        self.recorder.count("orders: delivered")
        order.is_done.set()

    # --- Comparing sent and seen locations ---

    # Notes that the backend has stored a location.
    def _note_stored(self, rider: Rider, recorded_at: str, sent_at: float) -> None:
        """Remember a location, and complete what a customer saw already.

        Args:
            rider: Who sent it.
            recorded_at: Time given by the server. It identifies the location.
            sent_at: When the request was sent.
        """
        rider.sent_count += 1
        rider.sent.append((recorded_at, rider.sent_count, sent_at))
        for follower, seen_at in self._early.pop((rider.account.id, recorded_at), ()):
            self._note_seen(follower, rider.sent_count, sent_at, seen_at)

    # Notes that a customer has seen a location.
    def note_location(
        self,
        follower: Follower,
        rider_id: str,
        recorded_at: str,
        seen_at: float,
        *,
        is_update: bool,
    ) -> None:
        """Match a received location with the request that caused it.

        Args:
            follower: Who received it.
            rider_id: Who sent it.
            recorded_at: Time given by the server.
            seen_at: When it arrived.
            is_update: False for the snapshot, whose location may be old.
        """
        rider = self._riders_by_id.get(rider_id)
        if rider is None:
            return
        for known_at, number, sent_at in reversed(rider.sent):
            if known_at == recorded_at:
                if is_update:
                    self._note_seen(follower, number, sent_at, seen_at)
                else:
                    follower.last_number = number
                return
        # The event can overtake the answer to the rider.
        if is_update:
            self._early[rider_id, recorded_at].append((follower, seen_at))

    # Measures one location.
    def _note_seen(
        self, follower: Follower, number: int, sent_at: float, seen_at: float
    ) -> None:
        """Record the delay, and count locations that were left out before it.

        Args:
            follower: Who received it.
            number: Number of the location.
            sent_at: When the rider sent it.
            seen_at: When the customer had it.
        """
        # The first one may be old: the customer gets the last known position when a
        # rider is assigned. Waiting for the assignment is not a delay of the location.
        if follower.last_number is None:
            follower.last_number = number
            return
        # The same location again, because something else has changed.
        if number <= follower.last_number:
            return
        self.recorder.add_duration(LOCATION_LATENCY, (seen_at - sent_at) * 1000)
        self.recorder.count("locations: seen by customers")
        if number > follower.last_number + 1:
            self.recorder.count(
                "locations: skipped in streams", number - follower.last_number - 1
            )
        follower.last_number = number
