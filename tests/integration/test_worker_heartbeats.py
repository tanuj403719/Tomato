"""Tests of the workers' signs of life, with real Redis and real processes."""

import asyncio
import logging
import signal
from datetime import UTC, datetime, timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.repositories import worker_heartbeats
from app.repositories.worker_heartbeats import (
    HeartbeatReport,
    WorkerHeartbeatRepository,
    WorkerInstance,
    WorkerType,
)
from app.services.system_monitor import WorkerState, judge_group, judge_instance
from app.services.worker_heartbeat import WorkerHeartbeat
from app.workers.outbox_publisher import run_publisher
from tests.integration.demo import open_demo_app
from tests.integration.network import open_proxy
from tests.integration.operations import open_visitor
from tests.integration.outbox import add_events, read_event_ids
from tests.integration.workers import (
    breakable_redis,
    start_worker_process,
    through_proxy,
    wait_until,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_events")]

PUBLISHER = WorkerType.OUTBOX_PUBLISHER
DISPATCHER = WorkerType.DISPATCH_WORKER


# Gives tests the same view of Redis as the application.
def make_heartbeats(redis: Redis, settings: Settings) -> WorkerHeartbeatRepository:
    """Return a repository that uses the keys of the current test.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
    """
    return WorkerHeartbeatRepository(redis, settings.redis_key_prefix)


# Reads what is known about the publishers.
async def load_publishers(redis: Redis, settings: Settings) -> list[WorkerInstance]:
    """Return all publishers, the one that reported last at the front.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
    """
    return (await make_heartbeats(redis, settings).load())[PUBLISHER]


# --- Storage ---


# Checks a report from the start to its end.
async def test_report_expires_but_the_worker_is_remembered(
    redis: Redis, settings: Settings
) -> None:
    """Afterwards it is known when the worker last reported, and nothing more."""
    heartbeats = make_heartbeats(redis, settings)
    assert await heartbeats.load() == {PUBLISHER: [], DISPATCHER: []}

    report = HeartbeatReport(1500, 20, {"publisher": "Redis unavailable"}, 3)
    await heartbeats.save(PUBLISHER, "a", report, 0.3)

    [alive] = await load_publishers(redis, settings)
    assert alive.report == report
    assert abs(datetime.now(UTC) - alive.last_heartbeat_at) < timedelta(seconds=30)
    assert judge_instance(alive) is WorkerState.DEGRADED

    await asyncio.sleep(0.4)
    [silent] = await load_publishers(redis, settings)
    assert silent == WorkerInstance("a", alive.last_heartbeat_at, None)
    assert judge_instance(silent) is WorkerState.SILENT


# Checks that every key goes away by itself.
async def test_all_keys_expire(redis: Redis, settings: Settings) -> None:
    """A normal report lasts for its lifetime, a goodbye and the list for a day."""
    heartbeats = make_heartbeats(redis, settings)
    await heartbeats.save(PUBLISHER, "a", HeartbeatReport(1), 20)
    await heartbeats.save(PUBLISHER, "b", HeartbeatReport(1, is_stopping=True), 20)

    prefix = f"{settings.redis_key_prefix}:workers:outbox-publisher"
    lifetimes = [await redis.ttl(key) for key in (f"{prefix}:a", f"{prefix}:b", prefix)]

    day = 24 * 3600
    assert 18 <= lifetimes[0] <= 20
    assert day - 10 <= lifetimes[1] <= day
    assert day - 10 <= lifetimes[2] <= day


# Checks several processes of one kind.
async def test_instances_are_kept_apart(redis: Redis, settings: Settings) -> None:
    """One working process is enough, whatever happened to the others."""
    heartbeats = make_heartbeats(redis, settings)
    await heartbeats.save(PUBLISHER, "crashed", HeartbeatReport(1), 0.01)
    await heartbeats.save(PUBLISHER, "stopped", HeartbeatReport(1, is_stopping=True), 9)
    await asyncio.sleep(0.05)
    assert judge_group(await load_publishers(redis, settings)) is WorkerState.STOPPED

    await heartbeats.save(PUBLISHER, "new", HeartbeatReport(1), 9)

    found = await load_publishers(redis, settings)
    assert [instance.id for instance in found] == ["new", "stopped", "crashed"]
    assert judge_group(found) is WorkerState.RUNNING
    assert (await heartbeats.load())[DISPATCHER] == []


# Checks that endless restarts cannot fill Redis.
async def test_number_of_remembered_workers_is_limited(
    redis: Redis, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the latest ones stay in the list."""
    monkeypatch.setattr(worker_heartbeats, "_MAX_INSTANCES", 3)
    heartbeats = make_heartbeats(redis, settings)
    for number in range(6):
        await heartbeats.save(PUBLISHER, str(number), HeartbeatReport(1), 9)
        await asyncio.sleep(0.002)

    found = await load_publishers(redis, settings)

    assert [instance.id for instance in found] == ["5", "4", "3"]


# Checks a mix of old and new versions during an update.
async def test_unknown_fields_are_ignored(redis: Redis, settings: Settings) -> None:
    """A newer worker may report more than this version understands."""
    heartbeats = make_heartbeats(redis, settings)
    await heartbeats.save(PUBLISHER, "a", HeartbeatReport(1), 9)
    key = f"{settings.redis_key_prefix}:workers:outbox-publisher:a"
    await redis.set(key, '{"uptime_ms": 5, "mood": "good"}', ex=9)

    [instance] = await load_publishers(redis, settings)

    assert instance.report == HeartbeatReport(5)


# --- Sending ---


# Checks that observing never harms the work.
async def test_worker_survives_an_outage_of_its_heartbeats(
    redis: Redis, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """The first failure is logged, and the reports continue by themselves."""
    fast = settings.model_copy(update={"worker_heartbeat_interval_seconds": 0.02})
    async with breakable_redis(settings) as (proxy, broken):
        heartbeat = WorkerHeartbeat(
            make_heartbeats(broken, settings), PUBLISHER, "a", {"publisher": 1}, fast
        )
        with caplog.at_level(logging.INFO):
            async with heartbeat.reporting():
                # Tells whether a report has arrived.
                async def has_arrived() -> bool:
                    """Return whether the worker is known."""
                    return bool(await load_publishers(redis, settings))

                await wait_until(has_arrived)
                await proxy.stop()
                await asyncio.sleep(0.2)
                # The numbers are still collected meanwhile.
                heartbeat.succeeded("publisher")
                await proxy.start()

                # Tells whether a report from after the outage has arrived.
                async def has_recovered() -> bool:
                    """Return whether the success is known."""
                    [instance] = await load_publishers(redis, settings)
                    report = instance.report
                    return bool(report and report.last_success_age_ms is not None)

                await wait_until(has_recovered)

    messages = [record.message for record in caplog.records]
    assert messages.count("Heartbeat not sent") == 1
    assert messages.count("Heartbeats arrive again") == 1
    [stopped] = await load_publishers(redis, settings)
    assert judge_instance(stopped) is WorkerState.STOPPED


# Checks that a frozen Redis cannot hold up the end of a worker.
async def test_goodbye_does_not_wait_forever(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker stops in time, although nobody hears its goodbye."""
    monkeypatch.setattr("app.services.worker_heartbeat._SEND_TIMEOUT_SECONDS", 0.2)
    async with breakable_redis(settings) as (proxy, broken):
        heartbeat = WorkerHeartbeat(
            make_heartbeats(broken, settings),
            PUBLISHER,
            "a",
            {"publisher": 1},
            settings,
        )
        proxy.freeze()
        async with asyncio.timeout(2), heartbeat.reporting():
            await asyncio.sleep(0.01)
        proxy.unfreeze()


# Checks the real loop of a worker.
async def test_publisher_reports_what_it_experiences(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """It publishes as before. While PostgreSQL is away, it says so and recovers."""
    fast = {
        "worker_heartbeat_interval_seconds": 0.05,
        "outbox_poll_interval_seconds": 0.05,
        "outbox_retry_base_seconds": 0.05,
        "outbox_retry_max_seconds": 0.05,
    }
    [event_id] = await add_events(engine)
    url = make_url(settings.database_url.get_secret_value())
    async with open_proxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        broken = settings.model_copy(
            update=fast
            | {"database_url": through_proxy(settings.database_url, proxy.port)}
        )
        worker = asyncio.create_task(run_publisher(broken, stop))

        # Waits for a certain state of the only publisher.
        async def wait_for(state: WorkerState) -> WorkerInstance:
            """Return the publisher as soon as it is in this state.

            Args:
                state: State to wait for.
            """
            found: list[WorkerInstance] = []

            # Compares the current state.
            async def is_reached() -> bool:
                """Return whether the state is reached."""
                found[:] = await load_publishers(redis, settings)
                return bool(found) and judge_group(found) is state

            await wait_until(is_reached)
            return found[0]

        await wait_for(WorkerState.RUNNING)

        # Tells whether the event has arrived.
        async def is_published() -> bool:
            """Return whether Redis has the event."""
            return event_id in await read_event_ids(redis, settings)

        await wait_until(is_published)
        await proxy.stop()
        failing = await wait_for(WorkerState.DEGRADED)
        assert failing.report is not None
        assert list(failing.report.problems) == ["publisher"]
        assert failing.report.recent_errors >= 1
        # A name and never the message, which contains the address of the server.
        assert "127.0.0.1" not in str(failing.report)

        await proxy.start()
        recovered = await wait_for(WorkerState.RUNNING)
        assert recovered.report is not None
        # What happened a moment ago is still mentioned.
        assert recovered.report.recent_errors >= 1
        stop.set()
        await worker

    [stopped] = await load_publishers(redis, settings)
    assert judge_instance(stopped) is WorkerState.STOPPED


# --- Real processes ---


# Checks what the control center says about a planned stop and about a crash.
@pytest.mark.parametrize(
    ("ending", "expected"),
    [(signal.SIGTERM, "STOPPED"), (signal.SIGKILL, "SILENT")],
)
async def test_visitor_sees_how_a_worker_ended(
    settings: Settings, ending: signal.Signals, expected: str
) -> None:
    """The other worker, which was never started, is not mixed up with it."""
    async with (
        open_demo_app(settings, system_metrics_max_age_seconds=0) as app,
        open_visitor(app) as visitor,
    ):
        # Reads the states of both workers.
        async def states() -> dict[str, str]:
            """Return type -> state."""
            body = await visitor.look("workers")
            return {worker["type"]: worker["state"] for worker in body["workers"]}

        unseen = {"outbox-publisher": "NOT_SEEN", "dispatch-worker": "NOT_SEEN"}
        assert await states() == unseen
        process = await start_worker_process(
            "app.workers.outbox_publisher",
            settings,
            WORKER_HEARTBEAT_INTERVAL_SECONDS="0.5",
            WORKER_HEARTBEAT_TTL_SECONDS="1",
        )
        try:
            # Tells whether the publisher has finished its first round.
            async def is_working() -> bool:
                """Return whether the publisher has reported a success."""
                publisher = (await visitor.look("workers"))["workers"][0]
                return publisher["last_success_at"] is not None

            await wait_until(is_working)
            body = (await visitor.look("workers"))["workers"][0]
            assert body["state"] == "RUNNING"
            assert body["running_instances"] == 1
        finally:
            process.send_signal(ending)
            await process.communicate()

        # Tells whether the end is known.
        async def has_ended() -> bool:
            """Return whether the publisher is in the expected state."""
            return (await states())["outbox-publisher"] == expected

        await wait_until(has_ended)
        assert (await states())["dispatch-worker"] == "NOT_SEEN"
        body = (await visitor.look("workers"))["workers"][0]
        assert body["running_instances"] == 0
        # The last heartbeat is still known, so the page can say since when.
        assert body["last_heartbeat_at"] is not None


# Checks the worker with several loops.
async def test_dispatch_worker_reports_all_loops(
    redis: Redis, settings: Settings
) -> None:
    """Two processes run side by side, each with a name of its own."""
    processes = [
        await start_worker_process(
            "app.workers.dispatch_worker",
            settings,
            WORKER_HEARTBEAT_INTERVAL_SECONDS="0.5",
        )
        for _ in range(2)
    ]
    try:
        # Tells whether both have reported a success.
        async def both_work() -> bool:
            """Return whether both processes are known and healthy."""
            found = (await make_heartbeats(redis, settings).load())[DISPATCHER]
            return len(found) == 2 and all(
                judge_instance(instance) is WorkerState.RUNNING
                and instance.report is not None
                and instance.report.last_success_age_ms is not None
                for instance in found
            )

        await wait_until(both_work)
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            await process.communicate()

    found = (await make_heartbeats(redis, settings).load())[DISPATCHER]
    assert [judge_instance(instance) for instance in found] == [WorkerState.STOPPED] * 2
    assert len({instance.id for instance in found}) == 2
