"""Runs one profile from start to end and returns its results."""

import asyncio
import contextlib
import re
import signal
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import asyncpg
from redis.asyncio import Redis

from app.core.config import Settings
from app.db.redis import create_redis_client
from app.repositories.worker_heartbeats import WorkerType
from load_testing.api import ACCEPT, CREATE_ORDER, SEND_LOCATION, SET_STATUS, Api
from load_testing.checks import (
    count_orders,
    find_violations,
    measure_dispatch,
    read_top_queries,
)
from load_testing.environment import (
    API_PORT,
    ROOT,
    LoadTestError,
    Services,
    check_target,
    connect,
    create_settings,
    reset_database,
)
from load_testing.metrics import Histogram, Recorder
from load_testing.monitor import Monitor
from load_testing.profiles import Profile, Stage
from load_testing.viewers import Viewers, create_viewer_settings
from load_testing.workload import LOCATION_LATENCY, SCHEDULE_DELAY, Simulation

# Shorter than in operation, so that an ignored offer does not stop a short test.
TEST_SETTINGS = {
    "dispatch_offer_ttl_seconds": 10,
    "dispatch_rider_cooldown_seconds": 10,
}
# The stress test ends when one of these limits is exceeded.
_MOST_FAILURES = 0.01
_SLOWEST_P95_MS = 1000
_MOST_DROPPED = 0.01
# macOS reports 4 when it has to end programs to get memory back.
_CRITICAL_PRESSURE = 4


# Says how to run a profile.
@dataclass(frozen=True)
class Options:
    """Everything about a run that is not part of the profile.

    Attributes:
        base_url: Address that gets the load.
        seed: Start of the random numbers.
        max_in_flight: Most simultaneous requests, without streams.
        api_processes: Number of Uvicorn worker processes.
        workers: Number of dispatch workers.
        settings: Application settings that differ from the defaults.
        viewers: Number of people who look at the control center during the test.
        code: Directory with the application to run. Another one than this project
            allows a comparison with an older version.
    """

    base_url: str = f"http://127.0.0.1:{API_PORT}"
    seed: int = 1
    max_in_flight: int = 500
    api_processes: int = 1
    workers: int = 1
    settings: Mapping[str, Any] = field(default_factory=dict)
    viewers: int = 0
    code: Path = ROOT


# Holds everything that is open during a test.
@dataclass
class TestBench:
    """A running copy of the system with direct access to its servers.

    Attributes:
        settings: Settings of all programs.
        services: The programs.
        database: Connection for preparing and evaluating.
        monitor_database: Connection for the monitor alone.
        redis: Client for the Redis of the load tests.
    """

    settings: Settings
    services: Services
    database: asyncpg.Connection
    monitor_database: asyncpg.Connection
    redis: Redis


# Turns Ctrl+C into a request to finish.
@contextlib.contextmanager
def noticing_interrupts() -> Any:
    """Provide an event that is set by Ctrl+C or SIGTERM.

    The test then ends early, writes what it has measured, and cleans up.
    """
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    numbers = (signal.SIGINT, signal.SIGTERM)
    for number in numbers:
        loop.add_signal_handler(number, stop.set)
    try:
        yield stop
    finally:
        for number in numbers:
            loop.remove_signal_handler(number)


# Provides a fresh system.
@contextlib.asynccontextmanager
async def open_bench(name: str, options: Options) -> AsyncIterator[TestBench]:
    """Start all programs with a new database and new Redis keys, and clean up.

    Args:
        name: Name of the run, used for the logs.
        options: How to run.
    """
    await reset_database(options.code)
    prefix = f"load-{uuid.uuid4().hex[:12]}"
    settings = create_settings(prefix, **(TEST_SETTINGS | dict(options.settings)))
    services = Services(
        settings,
        f"{name}-{datetime.now():%m%d-%H%M%S}",
        api_processes=options.api_processes,
        workers=options.workers,
        code=options.code,
    )
    redis = create_redis_client(settings)
    database, monitor_database = await connect(), await connect()
    try:
        await database.execute("SELECT pg_stat_statements_reset()")
        with services.running():
            check_target(options.base_url)
            yield TestBench(settings, services, database, monitor_database, redis)
    finally:
        # Exactly the keys that the application creates. Nothing is flushed. The reports
        # of the single worker processes expire by themselves.
        await redis.delete(
            f"{prefix}:riders:geo",
            f"{prefix}:riders:last_seen",
            f"{prefix}:{settings.dispatch_stream_name}",
            *(f"{prefix}:workers:{worker_type}" for worker_type in WorkerType),
        )
        await redis.aclose()
        await database.close()
        await monitor_database.close()


# Refuses plans that cannot work.
def check_plan(profile: Profile) -> None:
    """Make sure that the riders can carry the orders.

    Args:
        profile: Profile to check.

    Raises:
        LoadTestError: If orders would only pile up because there are too few riders.
            That would say nothing about the speed of the backend.
    """
    places = profile.peak.riders * profile.rider_capacity
    if profile.allow_overload or profile.needed_places <= 0.8 * places:
        return
    raise LoadTestError(
        f"About {profile.needed_places:.0f} orders would be on their way at once, but "
        f"{profile.peak.riders} riders have {places} places. Use more riders, or "
        "--allow-overload to test this on purpose."
    )


# Runs a complete profile.
async def run_profile(name: str, profile: Profile, options: Options) -> dict[str, Any]:
    """Start the system, run every stage, and collect the results.

    Args:
        name: Name of the profile.
        profile: What to simulate.
        options: How to run.
    """
    check_plan(profile)
    recorder = Recorder()
    # The codes for the viewers are secrets. So these settings are not part of the
    # results.
    secret_settings = create_viewer_settings(options.viewers) if options.viewers else {}
    complete = replace(options, settings=dict(options.settings) | secret_settings)
    with noticing_interrupts() as stop:
        async with open_bench(name, complete) as bench:
            api = Api(
                options.base_url,
                bench.settings.payment_webhook_secret,
                recorder,
                options.max_in_flight,
            )
            simulation = Simulation(profile, api, options.seed)
            await simulation.prepare(bench.database)
            viewers = Viewers(
                api,
                options.base_url,
                bench.settings,
                options.viewers,
                seed=options.seed,
            )
            await viewers.prepare()
            monitor = Monitor(
                bench.monitor_database,
                bench.redis,
                bench.settings,
                lambda: {
                    label: process.pid
                    for label, process in bench.services.processes.items()
                },
                lambda: {
                    "open streams": simulation.open_streams,
                    "requests in flight": api.in_flight,
                    "unfinished orders": simulation.unfinished,
                },
            )
            watching = asyncio.create_task(monitor.run())
            try:
                await viewers.start()
                result = await _run_stages(
                    profile, simulation, monitor, bench, recorder, stop
                )
            finally:
                await viewers.stop()
                await simulation.stop()
                watching.cancel()
                await asyncio.gather(watching, return_exceptions=True)
            log_directory = bench.services.log_directory
    return {
        "profile": name,
        "description": profile.description,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "workload": asdict(profile) | {"seed": options.seed},
        "options": {
            "api_processes": options.api_processes,
            "dispatch_workers": options.workers,
            "max_in_flight": options.max_in_flight,
            "viewers": options.viewers,
            "changed_settings": TEST_SETTINGS | dict(options.settings),
        },
        **result,
        "logs": read_logs(log_directory),
    }


# Runs the stages of a prepared simulation.
async def _run_stages(
    profile: Profile,
    simulation: Simulation,
    monitor: Monitor,
    bench: TestBench,
    recorder: Recorder,
    stop: asyncio.Event,
) -> dict[str, Any]:
    """Warm up, run each stage, wait for open orders, and evaluate.

    Args:
        profile: What to simulate.
        simulation: Prepared simulation.
        monitor: Monitor that is running.
        bench: The running system.
        recorder: Where the clients put their results.
        stop: Set by Ctrl+C.
    """
    database = bench.database
    simulation.start()
    await simulation.set_stage(profile.stages[0])
    await _wait(profile.warm_up_seconds, stop, monitor)
    # The statistics of the preparation would only confuse.
    await database.execute("SELECT pg_stat_statements_reset()")

    stages: list[tuple[Stage, float, datetime, datetime]] = []
    overload: list[str] = []
    for stage in profile.stages:
        if stop.is_set() or overload:
            break
        print(
            f"  {stage.name}: {stage.seconds:.0f} s, "
            f"{stage.orders_per_second:g} orders/s, {stage.riders} riders, "
            f"{stage.streams} streams",
            flush=True,
        )
        recorder.stage = stage.name
        monitor.set_stage(stage.name)
        started_at, start = time.monotonic(), await _read_clock(database)
        await simulation.set_stage(stage)
        await _wait(stage.seconds, stop, monitor)
        seconds = time.monotonic() - started_at
        stages.append((stage, seconds, start, await _read_clock(database)))
        if monitor.memory_pressure >= _CRITICAL_PRESSURE:
            overload.append("macOS reports critical memory pressure")
        if profile.is_stress:
            overload += find_overload(stage, recorder, monitor)

    recorder.stage = "drain"
    monitor.set_stage("drain")
    drained = await simulation.drain(0 if stop.is_set() else profile.drain_seconds)
    end = await _read_clock(database)
    await monitor.check()
    violations = await find_violations(database)
    top_queries = await read_top_queries(database)

    results = {}
    for stage, seconds, start, finish in stages:
        summary = recorder.summary(stage.name, seconds)
        counts = summary["counts"]
        results[stage.name] = {
            "load": asdict(stage),
            "throughput": {
                "orders_planned_per_second": stage.orders_per_second,
                "orders_arrived_per_second": _rate(counts, "orders: planned", seconds),
                "orders_created_per_second": _rate(counts, "orders: created", seconds),
                "orders_delivered_per_second": _rate(
                    counts, "orders: delivered", seconds
                ),
                "locations_planned_per_second": round(
                    stage.riders / profile.ping_seconds, 1
                ),
                "locations_stored_per_second": _rate(
                    counts, "locations: stored", seconds
                ),
            },
            "clients": summary,
            "dispatch": await measure_dispatch(database, start, finish),
            "resources": monitor.summary(stage.name),
        }
    return {
        "was_interrupted": stop.is_set(),
        "stopped_because": overload,
        "stages": results,
        "drain": {
            "seconds": round(drained, 1),
            "unfinished_orders": simulation.unfinished,
        },
        "dispatch_overall": await measure_dispatch(database, stages[0][2], end)
        if stages
        else {},
        "orders": {
            "clients": {
                name.removeprefix("orders: "): number
                for name, number in sorted(recorder.counters.items())
                if name.startswith("orders: ")
            },
            "database": await count_orders(database),
        },
        "counters": dict(sorted(recorder.counters.items())),
        "correctness": {
            "checks_during_the_test": monitor.checks,
            "violations_during_the_test": monitor.violations,
            "violations_at_the_end": violations,
            "violations_seen_by_clients": dict(simulation.violations),
        },
        "memory_pressure": monitor.memory_pressure,
        "timeline": monitor.timeline,
        "top_queries": top_queries,
    }


# Waits, but not longer than sensible.
async def _wait(seconds: float, stop: asyncio.Event, monitor: Monitor) -> None:
    """Let the simulation run until the time is over or the test must end.

    Args:
        seconds: Planned time.
        stop: Set by Ctrl+C.
        monitor: Knows when the computer runs out of memory.
    """
    end = time.monotonic() + seconds
    while not stop.is_set() and (remaining := end - time.monotonic()) > 0:
        if monitor.memory_pressure >= _CRITICAL_PRESSURE:
            return
        try:
            async with asyncio.timeout(min(remaining, 1)):
                await stop.wait()
        except TimeoutError:
            pass


# Reads the clock that all stored times come from.
async def _read_clock(database: asyncpg.Connection) -> datetime:
    """Return the time of PostgreSQL.

    Args:
        database: Direct connection to the load test database.
    """
    return await database.fetchval("SELECT clock_timestamp()")


# Calculates a rate.
def _rate(counts: Mapping[str, int], name: str, seconds: float) -> float:
    """Return how often something happened per second.

    Args:
        counts: Counters of a stage.
        name: Name of the counter.
        seconds: Length of the stage.
    """
    return round(counts.get(name, 0) / seconds, 2)


# Decides whether a stage was too much.
def find_overload(stage: Stage, recorder: Recorder, monitor: Monitor) -> list[str]:
    """Return the limits that were exceeded, so the stress test can stop safely.

    Args:
        stage: Stage that has just ended.
        recorder: Results of the clients.
        monitor: Results of the monitor.
    """
    reasons = []
    failures = recorder.failure_share(stage.name)
    if failures > _MOST_FAILURES:
        reasons.append(f"{failures:.1%} of the requests failed")
    for operation in (SEND_LOCATION, CREATE_ORDER, SET_STATUS, ACCEPT):
        p95 = recorder.percentile(stage.name, operation, 95)
        if p95 > _SLOWEST_P95_MS:
            reasons.append(f"p95 of {operation} is {p95:.0f} ms")
    counts = recorder.summary(stage.name, stage.seconds)["counts"]
    for kind in ("locations", "orders"):
        planned = counts.get(f"{kind}: planned", 0)
        dropped = counts.get(f"{kind}: dropped, system too slow", 0)
        if planned and dropped / planned > _MOST_DROPPED:
            reasons.append(f"{dropped / planned:.1%} of the {kind} were dropped")
    waiting = monitor.latest.get("backlog: due_jobs", 0)
    # More than ten seconds of new orders are waiting, and it keeps growing.
    if waiting > 10 * stage.orders_per_second:
        reasons.append(f"{waiting:.0f} dispatch jobs were overdue")
    return reasons


# Evaluates the output of the programs.
def read_logs(directory: Path) -> dict[str, Any]:
    """Return the duration of the searches, and how often each problem was logged.

    Args:
        directory: Directory with one file per program.
    """
    searches, empty = Histogram(), 0
    problems: Counter[str] = Counter()
    for path in sorted(directory.glob("*.log")):
        with path.open(errors="replace") as file:
            for line in file:
                if "Nearby search completed" in line:
                    if match := re.search(r"riders=(\d+) duration_ms=([\d.]+)", line):
                        searches.add(float(match[2]))
                        empty += match[1] == "0"
                elif match := re.search(
                    r"\| (WARNING|ERROR|CRITICAL) +\| \S+ \| ([^|]+)", line
                ):
                    problems[f"{path.stem}: {match[1]}: {match[2].strip()}"] += 1
    return {
        # Without the path to the project, which would tell who measured this.
        "directory": "/".join(directory.parts[-4:]),
        "rider_searches_ms": searches.summary(),
        "rider_searches_without_result": empty,
        "warnings_and_errors": dict(problems.most_common(20)),
    }


__all__ = [
    "LOCATION_LATENCY",
    "SCHEDULE_DELAY",
    "Options",
    "TestBench",
    "check_plan",
    "find_overload",
    "noticing_interrupts",
    "open_bench",
    "read_logs",
    "run_profile",
]
