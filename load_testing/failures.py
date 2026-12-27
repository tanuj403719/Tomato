"""Breaks one part of the isolated system after another and measures the recovery.

Three terms that are easily confused:

- **Availability:** are requests answered at this moment?
- **Durability:** does confirmed data survive a crash?
- **Recovery:** does the system continue by itself, and how soon?
"""

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import asyncpg
from redis.exceptions import RedisError

from load_testing.api import Account, Api
from load_testing.checks import count_orders, find_violations, read_backlog
from load_testing.environment import connect, control_container
from load_testing.http_client import build_request
from load_testing.metrics import Recorder
from load_testing.profiles import Profile, Stage
from load_testing.runner import (
    LOCATION_LATENCY,
    Options,
    TestBench,
    noticing_interrupts,
    open_bench,
    read_logs,
)
from load_testing.site import Site
from load_testing.workload import Simulation

_OUTAGE_SECONDS = 6
_LIMIT_SECONDS = 90
# What a question to a server can end with while that server is down. Anything else is a
# mistake of the test, and must be seen.
_OUTAGE_ERRORS = (
    OSError,
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    RedisError,
)
# Shorter than the default values, so that the crashes can be repeated quickly. The
# recovery after a crash takes about as long as the lease, and the repair of a lost
# message as long as the grace period and up to one interval.
_SHORT_LEASES = {
    "outbox_operation_timeout_seconds": 2.5,
    "outbox_claim_lease_seconds": 10,
    "dispatch_operation_timeout_seconds": 2.5,
    "dispatch_claim_lease_seconds": 10,
    "dispatch_pending_idle_timeout_seconds": 10,
    "dispatch_reconcile_grace_seconds": 12,
    "dispatch_reconcile_interval_seconds": 5,
    # Restaurants answer at once here, except in the test about deadlines.
    "restaurant_acceptance_timeout_seconds": 8,
}


# Measures how long something takes to become true.
async def _measure_until(
    condition: Callable[[], Awaitable[bool]], limit: float = _LIMIT_SECONDS
) -> float | None:
    """Return the seconds until a condition holds, or None if it never does.

    Args:
        condition: Asked again and again. Failed connections count as no, because
            servers may still be down.
        limit: Longest time to wait.
    """
    started_at = time.monotonic()
    while (waited := time.monotonic() - started_at) < limit:
        try:
            async with asyncio.timeout(2):
                if await condition():
                    return round(time.monotonic() - started_at, 2)
        # A timeout is an OSError as well.
        except _OUTAGE_ERRORS:
            pass
        await asyncio.sleep(0.05 if waited < 20 else 0.2)
    return None


# Waits for something that must happen.
async def _expect(condition: Callable[[], Awaitable[bool]], what: str) -> float:
    """Return the seconds until a condition holds.

    Args:
        condition: Asked again and again.
        what: Description for the error.

    Raises:
        RuntimeError: If it does not happen. The scenario means nothing then.
    """
    seconds = await _measure_until(condition)
    if seconds is None:
        raise RuntimeError(f"Did not happen: {what}")
    return seconds


# Reads one value with a connection of its own.
async def _fetch(query: str, *values: Any) -> Any:
    """Return the first value of a query. Connections may have died in a test.

    Args:
        query: SQL with ``$1`` for the first value.
        *values: Values of the parameters.
    """
    connection = await connect()
    try:
        return await connection.fetchval(query, *values)
    finally:
        await connection.close()


# --- Outages while people use the system ---


# Runs all outages.
class OutageTest:
    """Interrupts servers and programs while orders are being delivered."""

    # Stores what is needed.
    def __init__(self, bench: TestBench, api: Api, simulation: Simulation) -> None:
        """Create the test.

        Args:
            bench: The running system.
            api: Client of the simulation.
            simulation: Simulation that is running.
        """
        self._bench = bench
        self._api = api
        self._simulation = simulation
        self._recorder = api.recorder

    # Asks whether the API considers itself healthy.
    async def _is_healthy(self) -> bool:
        """Return whether PostgreSQL and Redis answer the API."""
        answer = await self._api.pool.request(build_request("GET", "/health"), 2)
        return answer.status == 200

    # Asks whether work is waiting.
    async def _is_backlog_empty(self) -> bool:
        """Return whether every queue contains only fresh work."""
        backlog = await self._read_backlog()
        return (
            backlog["oldest_outbox_event_seconds"] < 1.5
            and (backlog["stream_lag"] or 0) == 0
            and (backlog["unconfirmed_messages"] or 0) <= 1
            and backlog["due_jobs"] <= 2
        )

    # Reads all queues.
    async def _read_backlog(self) -> dict[str, Any]:
        """Return the queue lengths, with a new connection to PostgreSQL."""
        connection = await connect()
        try:
            return await read_backlog(
                connection, self._bench.redis, self._bench.settings
            )
        finally:
            await connection.close()

    # Runs one outage.
    async def run(
        self,
        name: str,
        break_it: Callable[[], None],
        repair_it: Callable[[], None],
        seconds: float = _OUTAGE_SECONDS,
    ) -> dict[str, Any]:
        """Break something, wait, repair it, and measure until all is well.

        Args:
            name: Name in the report.
            break_it: Blocking function that starts the outage.
            repair_it: Blocking function that ends it.
            seconds: Length of the outage.
        """
        print(f"  {name}", flush=True)
        recorder = self._recorder
        streams = self._simulation.open_streams
        recorder.stage = f"{name}: outage"
        started_at = time.monotonic()
        await asyncio.to_thread(break_it)
        await asyncio.sleep(seconds)
        await asyncio.to_thread(repair_it)
        outage = time.monotonic() - started_at
        recorder.stage = f"{name}: recovery"

        # Asks whether the customers are back.
        async def are_streams_back() -> bool:
            """Return whether nearly as many streams are open as before."""
            return self._simulation.open_streams >= streams * 0.9

        healthy, drained, reconnected = await asyncio.gather(
            _measure_until(self._is_healthy),
            _measure_until(self._is_backlog_empty),
            _measure_until(are_streams_back),
        )
        # The next outage starts from a normal state.
        await asyncio.sleep(5)
        connection = await connect()
        try:
            violations = await find_violations(connection)
        finally:
            await connection.close()
        return {
            "outage_seconds": round(outage, 1),
            "seconds_until_healthy": healthy,
            "seconds_until_no_backlog": drained,
            "seconds_until_streams_are_back": reconnected,
            "requests_during_the_outage": _count_results(
                recorder.summary(f"{name}: outage", outage)["requests"]
            ),
            "violations": violations,
        }

    # Cuts the subscription again and again.
    async def lose_notifications(self, seconds: float) -> dict[str, Any]:
        """Disconnect everyone who listens to Pub/Sub, 20 times per second.

        Meanwhile only the regular refresh can bring news to the customers.

        Args:
            seconds: How long.
        """
        print("  Pub/Sub notifications lost", flush=True)
        recorder = self._recorder
        recorder.stage = "normal"
        await asyncio.sleep(seconds)
        recorder.stage = "notifications lost"
        kills = 0
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            kills += await self._bench.redis.execute_command(
                "CLIENT", "KILL", "TYPE", "pubsub"
            )
            await asyncio.sleep(0.05)
        recorder.stage = "notifications back"
        await asyncio.sleep(seconds)
        return {
            "connections_cut": kills,
            "location_latency_ms": {
                stage: recorder.summary(stage, seconds)["durations"].get(
                    LOCATION_LATENCY
                )
                for stage in ("normal", "notifications lost", "notifications back")
            },
        }


# Adds up the answers.
def _count_results(requests: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Return how many requests of each kind worked.

    Args:
        requests: Part ``requests`` of a stage.
    """
    result = {}
    for name, values in requests.items():
        good = values["succeeded"] + values["expected_rejections"]
        result[name] = {"attempted": values["attempted"], "worked": good}
    return result


# Runs normal traffic and interrupts it.
async def run_outages(options: Options) -> dict[str, Any]:
    """Interrupt Redis, PostgreSQL, the API and the notifications.

    Args:
        options: How to run.
    """
    profile = Profile(
        "Traffic during outages",
        (Stage("traffic", 60, 2, 200, 40),),
        # An app keeps trying for about 20 seconds.
        attempts=8,
        reconnects_per_minute=0,
    )
    recorder = Recorder()
    with noticing_interrupts() as stop:
        async with open_bench("outages", options) as bench:
            secret = bench.settings.payment_webhook_secret
            api = Api(options.base_url, secret, recorder, options.max_in_flight)
            simulation = Simulation(profile, api, options.seed)
            await simulation.prepare(bench.database)
            simulation.start()
            await simulation.set_stage(profile.stages[0])
            test = OutageTest(bench, api, simulation)
            results: dict[str, Any] = {}
            services = bench.services
            try:
                await asyncio.sleep(10)
                for name, break_it, repair_it, seconds in (
                    (
                        "Redis killed",
                        lambda: control_container("kill", "redis"),
                        lambda: control_container("start", "redis"),
                        _OUTAGE_SECONDS,
                    ),
                    (
                        "PostgreSQL killed",
                        lambda: control_container("kill", "postgres"),
                        lambda: control_container("start", "postgres"),
                        _OUTAGE_SECONDS,
                    ),
                    (
                        "API restarted with open streams",
                        lambda: services.stop("api"),
                        lambda: services.start("api"),
                        0,
                    ),
                ):
                    if not stop.is_set():
                        results[name] = await test.run(
                            name, break_it, repair_it, seconds
                        )
                if not stop.is_set():
                    results[
                        "Pub/Sub notifications lost"
                    ] = await test.lose_notifications(12)
                recorder.stage = "drain"
                await simulation.drain(profile.drain_seconds)
                connection = await connect()
                try:
                    orders = await count_orders(connection)
                    violations = await find_violations(connection)
                finally:
                    await connection.close()
            finally:
                await simulation.stop()
            log_directory = services.log_directory
    return {
        "scenarios": results,
        "orders": {
            "database": orders,
            "clients": {
                name: number
                for name, number in sorted(recorder.counters.items())
                if name.startswith(("orders: ", "streams: "))
            },
        },
        "violations_at_the_end": violations,
        "violations_seen_by_clients": dict(simulation.violations),
        "logs": read_logs(log_directory),
    }


# --- Crashes at an exact point ---


# Runs all crashes.
class CrashTest:
    """Kills a program between two steps, and lets a new one take over."""

    # Stores what is needed.
    def __init__(self, bench: TestBench, api: Api) -> None:
        """Create the test.

        Args:
            bench: The running system without its publisher and worker.
            api: Client for the backend.
        """
        self._services = bench.services
        self._redis = bench.redis
        self._settings = bench.settings
        self._api = api
        self._stream = (
            f"{bench.settings.redis_key_prefix}:{bench.settings.dispatch_stream_name}"
        )

    # Creates a place with one order.
    async def _prepare(self, number: int, *, are_online: bool = True) -> str:
        """Create a site and a READY order while nobody handles events.

        Args:
            number: Number of the site.
            are_online: Whether riders can be found.

        Returns:
            ID of the order.
        """
        self._site = Site(self._api, number)
        await self._site.create(3, 3, are_online=are_online)
        return await self._site.make_ready_order()

    # Drops commands that Redis received but did not execute.
    async def _forget_waiting(self, command: str) -> None:
        """Close the connections that wait with a command, then let Redis go on.

        The commands of a killed program can still be waiting in Redis. They must
        disappear, or the crash would come one step too late.

        Args:
            command: Name of the waiting command, in lower case.
        """
        for client in await self._redis.client_list():
            if client["cmd"].startswith(command):
                await self._redis.client_kill_filter(_id=client["id"])
        await self._redis.client_unpause()

    # Counts the jobs of an order.
    async def _has_job(self, order_id: str) -> bool:
        """Return whether exactly one job exists.

        Args:
            order_id: The order.
        """
        query = "SELECT count(*) FROM dispatch_jobs WHERE order_id = $1"
        return await _fetch(query, order_id) == 1

    # Accepts the order.
    async def _accept(self, order_id: str) -> Account:
        """Accept an offer. If it ends in that very moment, wait for the next one.

        Args:
            order_id: The order.

        Returns:
            The rider who has the order now.

        Raises:
            RuntimeError: If no offer could be accepted.
        """
        for _ in range(3):
            offers = (await self._site.wait_for_offers([order_id], 1))[order_id]
            rider, offer = offers[0]
            answer = await self._api.accept(rider, offer["offer_id"])
            if answer is not None and answer.status == 200:
                return rider
        raise RuntimeError("No offer could be accepted")

    # Lets the order reach its customer.
    async def _finish(self, order_id: str) -> dict[str, Any]:
        """Deliver the order and describe the final state.

        Args:
            order_id: The order.
        """
        await self._site.ping()
        rider = await self._accept(order_id)
        await self._site.deliver(rider, order_id)
        entries = await self._redis.xrange(self._stream)
        copies = sum(fields["order_id"] == order_id for _, fields in entries)
        connection = await connect()
        try:
            violations = await find_violations(connection)
        finally:
            await connection.close()
        for name in ("publisher", "worker-1"):
            self._services.stop(name)
        return {
            "messages_in_redis": copies,
            "dispatch_jobs": await _fetch(
                "SELECT count(*) FROM dispatch_jobs WHERE order_id = $1", order_id
            ),
            "is_delivered": True,
            "violations": violations,
        }

    # Crash 1.
    async def publisher_before_sending(self) -> dict[str, Any]:
        """Kill the publisher after it claimed an event, before Redis has it."""
        order_id = await self._prepare(1)
        await self._redis.client_pause(30_000, all=False)
        self._services.start("publisher")
        await _expect(
            lambda: _fetch(
                "SELECT claim_token IS NOT NULL FROM outbox_events WHERE order_id = $1",
                order_id,
            ),
            "event claimed",
        )
        await asyncio.sleep(0.3)
        self._services.stop("publisher", signal.SIGKILL)
        await self._forget_waiting("xadd")
        entries = await self._redis.xrange(self._stream)
        is_sent = any(fields["order_id"] == order_id for _, fields in entries)
        self._services.start("publisher")
        self._services.start("worker-1")
        seconds = await _expect(lambda: self._has_job(order_id), "job created")
        return {
            "message_was_in_redis_at_the_crash": is_sent,
            "seconds_until_recovered": seconds,
        } | await self._finish(order_id)

    # Crash 2.
    async def publisher_after_sending(self) -> dict[str, Any]:
        """Kill the publisher after Redis stored the message, before it is noted."""
        order_id = await self._prepare(2)
        published = "SELECT published_at IS NOT NULL FROM outbox_events "
        published += "WHERE order_id = $1"
        await self._redis.client_pause(30_000, all=False)
        self._services.start("publisher")
        await _expect(
            lambda: _fetch(
                "SELECT claim_token IS NOT NULL FROM outbox_events WHERE order_id = $1",
                order_id,
            ),
            "event claimed",
        )
        blocker = await connect()
        try:
            async with blocker.transaction():
                await blocker.execute(
                    "SELECT FROM outbox_events WHERE order_id = $1 FOR UPDATE", order_id
                )
                await self._redis.client_unpause()

                # Asks whether the message has arrived.
                async def is_sent() -> bool:
                    """Return whether Redis has a message about the order."""
                    entries = await self._redis.xrange(self._stream)
                    return any(f["order_id"] == order_id for _, f in entries)

                await _expect(is_sent, "message sent")
                self._services.stop("publisher", signal.SIGKILL)
        finally:
            await blocker.close()
        was_noted = await _fetch(published, order_id)
        self._services.start("publisher")
        self._services.start("worker-1")
        seconds = await _expect(lambda: _fetch(published, order_id), "event noted")
        # Give the worker time to handle the second copy.
        await asyncio.sleep(1)
        return {
            "was_noted_at_the_crash": was_noted,
            "seconds_until_recovered": seconds,
        } | await self._finish(order_id)

    # Crash 3.
    async def consumer_before_confirming(self) -> dict[str, Any]:
        """Kill the worker after it saved the job, before it confirmed the message."""
        order_id = await self._prepare(3)
        self._services.start("publisher")
        blocker = await connect()
        try:
            async with blocker.transaction():
                await blocker.execute(
                    "SELECT FROM orders WHERE id = $1 FOR UPDATE", order_id
                )
                self._services.start("worker-1")
                await _expect(lambda: self._has_pending(1), "message received")
                await self._redis.client_pause(30_000, all=False)
        finally:
            await blocker.close()
        await _expect(lambda: self._has_job(order_id), "job saved")
        await asyncio.sleep(0.3)
        self._services.stop("worker-1", signal.SIGKILL)
        await self._forget_waiting("xack")
        was_pending = await self._has_pending(1)
        self._services.start("worker-1")
        seconds = await _expect(lambda: self._has_pending(0), "message confirmed")
        return {
            "message_was_unconfirmed_at_the_crash": was_pending,
            "seconds_until_recovered": seconds,
        } | await self._finish(order_id)

    # Crash 4.
    async def scheduler_during_a_job(self) -> dict[str, Any]:
        """Kill the worker while it searches riders for a claimed job."""
        order_id = await self._prepare(4, are_online=False)
        self._services.start("publisher")
        self._services.start("worker-1")
        # Right after a search without a result, there is enough time to put the riders
        # online and to freeze Redis before the next search.
        await _expect(
            lambda: _fetch(
                "SELECT available_at > now() + interval '3 seconds' "
                "FROM dispatch_jobs WHERE order_id = $1",
                order_id,
            ),
            "first search without a result",
        )
        await self._site.ping()
        # The next search will wait for an answer of the frozen server.
        await asyncio.to_thread(control_container, "pause", "redis")
        try:
            await _expect(
                lambda: _fetch(
                    "SELECT claim_token IS NOT NULL FROM dispatch_jobs "
                    "WHERE order_id = $1",
                    order_id,
                ),
                "job claimed",
            )
            await asyncio.sleep(0.3)
            self._services.stop("worker-1", signal.SIGKILL)
        finally:
            await asyncio.to_thread(control_container, "unpause", "redis")
        was_claimed = await _fetch(
            "SELECT claim_token IS NOT NULL FROM dispatch_jobs WHERE order_id = $1",
            order_id,
        )
        offers = "SELECT count(*) FROM rider_offers WHERE order_id = $1"
        if await _fetch(offers, order_id):
            raise RuntimeError("A rider was asked before the crash")
        self._services.start("worker-1")
        seconds = await _expect(
            lambda: _fetch(
                "SELECT count(*) > 0 FROM rider_offers WHERE order_id = $1", order_id
            ),
            "rider asked",
        )
        return {
            "job_was_claimed_at_the_crash": was_claimed,
            "seconds_until_recovered": seconds,
        } | await self._finish(order_id)

    # Failure 5.
    async def redis_loses_messages(self) -> dict[str, Any]:
        """Delete the stream after an event was published, before it was read."""
        order_id = await self._prepare(5)
        self._services.start("publisher")
        await _expect(
            lambda: _fetch(
                "SELECT published_at IS NOT NULL FROM outbox_events "
                "WHERE order_id = $1",
                order_id,
            ),
            "event published",
        )
        await self._redis.delete(self._stream)
        self._services.start("worker-1")
        # Found in the first round after the grace period. The rest is a reserve.
        limit = (
            self._settings.dispatch_reconcile_grace_seconds
            + self._settings.dispatch_reconcile_interval_seconds
            + 20
        )
        seconds = await _measure_until(lambda: self._has_job(order_id), limit)
        result: dict[str, Any] = {"seconds_until_recovered": seconds}
        if seconds is None:
            for name in ("publisher", "worker-1"):
                self._services.stop(name)
            return result | {"is_delivered": False}
        return result | await self._finish(order_id)

    # Failure 6.
    async def postgres_hesitates(self) -> dict[str, Any]:
        """Keep the worker waiting for PostgreSQL until it gives up, then let it go on.

        Nothing crashes here. A lock makes one query slower than the time limit of the
        worker, as it can happen on a busy server. This must not cost the order the
        whole time for which the worker had claimed the job.
        """
        order_id = await self._prepare(6)
        hesitation = self._settings.dispatch_operation_timeout_seconds + 1
        blocker = await connect()
        try:
            async with blocker.transaction():
                await blocker.execute(
                    "LOCK TABLE rider_offers IN ACCESS EXCLUSIVE MODE"
                )
                self._services.start("publisher")
                self._services.start("worker-1")
                await _expect(
                    lambda: _fetch(
                        "SELECT claim_token IS NOT NULL FROM dispatch_jobs "
                        "WHERE order_id = $1",
                        order_id,
                    ),
                    "job claimed",
                )
                await asyncio.sleep(hesitation)
        finally:
            await blocker.close()
        seconds = await _expect(
            lambda: _fetch(
                "SELECT count(*) > 0 FROM rider_offers WHERE order_id = $1", order_id
            ),
            "rider asked",
        )
        return {
            "hesitation_seconds": hesitation,
            "seconds_until_recovered": seconds,
        } | await self._finish(order_id)

    # Crash 7.
    async def worker_before_recording_a_refund(self) -> dict[str, Any]:
        """Kill the worker after the money went back, before that is written down.

        This is the most dangerous moment of a refund. The next worker cannot know
        whether the money went back. It asks again with the same key.
        """
        self._site = Site(self._api, 7)
        await self._site.create(1, 1)
        order_id = await self._site.make_paid_order()
        answer = await self._api.reject(self._site.restaurant, order_id)
        assert answer is not None and answer.status == 200
        claimed = "SELECT claim_token IS NOT NULL FROM refunds WHERE order_id = $1"
        blocker = await connect()
        try:
            async with blocker.transaction():
                # The worker can claim the refund and ask the payment system. To write
                # the result down, it needs this row.
                await blocker.execute(
                    "SELECT FROM orders WHERE id = $1 FOR UPDATE", order_id
                )
                self._services.start("worker-1")
                await _expect(lambda: _fetch(claimed, order_id), "refund claimed")
                await asyncio.sleep(0.3)
                self._services.stop("worker-1", signal.SIGKILL)
        finally:
            await blocker.close()
        was_claimed = await _fetch(claimed, order_id)
        self._services.start("worker-1")
        return {
            "refund_was_claimed_at_the_crash": was_claimed
        } | await self._wait_for_refund(order_id)

    # Failure 8.
    async def deadline_without_a_worker(self) -> dict[str, Any]:
        """Let the time to accept run out while no worker is running."""
        self._site = Site(self._api, 8)
        await self._site.create(1, 1)
        order_id = await self._site.make_paid_order()
        await asyncio.sleep(self._settings.restaurant_acceptance_timeout_seconds + 1)
        late = await self._api.set_status(
            self._site.restaurant, order_id, "ACCEPTED", expected=(409,)
        )
        before = await _fetch(
            "SELECT current_status FROM orders WHERE id = $1", order_id
        )
        self._services.start("worker-1")
        return {
            "status_without_a_worker": before,
            "answer_to_a_late_acceptance": late and late.status,
        } | await self._wait_for_refund(order_id)

    # Waits until a customer has the money.
    async def _wait_for_refund(self, order_id: str) -> dict[str, Any]:
        """Describe the final state of a cancelled order, and stop the worker.

        Args:
            order_id: The order.
        """
        seconds = await _expect(
            lambda: _fetch(
                "SELECT payment_status = 'REFUNDED' FROM orders WHERE id = $1", order_id
            ),
            "money back",
        )
        connection = await connect()
        try:
            violations = await find_violations(connection)
        finally:
            await connection.close()
        self._services.stop("worker-1")
        return {
            "seconds_until_recovered": seconds,
            "refunds": await _fetch(
                "SELECT count(*) FROM refunds WHERE order_id = $1", order_id
            ),
            "successful_refund_events": await _fetch(
                "SELECT count(*) FROM refund_events e JOIN refunds r "
                "ON r.id = e.refund_id "
                "WHERE r.order_id = $1 AND e.event_type = 'SUCCEEDED'",
                order_id,
            ),
            "violations": violations,
        }

    # Counts unconfirmed messages.
    async def _has_pending(self, number: int) -> bool:
        """Return whether exactly this many messages are unconfirmed.

        Args:
            number: Wanted number.
        """
        group = self._settings.dispatch_consumer_group
        return (await self._redis.xpending(self._stream, group))["pending"] == number


# Runs every crash with an order of its own.
async def run_crashes(options: Options) -> dict[str, Any]:
    """Crash the publisher and the worker at exact points.

    Args:
        options: How to run.
    """
    options = replace(options, settings=_SHORT_LEASES | dict(options.settings))
    results = {}
    with noticing_interrupts() as stop:
        async with open_bench("crashes", options) as bench:
            for name in ("publisher", "worker-1"):
                bench.services.stop(name)
            api = Api(
                options.base_url,
                bench.settings.payment_webhook_secret,
                Recorder(),
                options.max_in_flight,
            )
            test = CrashTest(bench, api)
            for name, scenario in (
                ("Publisher killed before XADD", test.publisher_before_sending),
                ("Publisher killed after XADD", test.publisher_after_sending),
                ("Worker killed before XACK", test.consumer_before_confirming),
                ("Worker killed during a search", test.scheduler_during_a_job),
                ("Redis lost the message", test.redis_loses_messages),
                ("PostgreSQL hesitated during a search", test.postgres_hesitates),
                (
                    "Worker killed before recording a refund",
                    test.worker_before_recording_a_refund,
                ),
                ("Deadline without a worker", test.deadline_without_a_worker),
            ):
                if stop.is_set():
                    break
                print(f"  {name}", flush=True)
                results[name] = await scenario()
            api.pool.close()
    return {
        "settings": {name: float(options.settings[name]) for name in _SHORT_LEASES},
        "scenarios": results,
    }
