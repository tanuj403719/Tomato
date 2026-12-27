"""Tests of what a worker says about itself, without Redis."""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.repositories.worker_heartbeats import HeartbeatReport, WorkerType
from app.services import worker_heartbeat
from app.services.worker_heartbeat import STALLED, WorkerHeartbeat


# Imitates a clock that a test can set.
class Clock:
    """Replaces ``time.monotonic``.

    Attributes:
        now: Current time in seconds.
    """

    # Starts somewhere.
    def __init__(self) -> None:
        """Create a clock. Where it starts does not matter, only differences do."""
        self.now = 1000.0

    # Returns the time.
    def __call__(self) -> float:
        """Return the time that the test has set."""
        return self.now


# Provides a clock that stands still.
@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Return the clock that the heartbeat uses.

    Args:
        monkeypatch: Pytest helper that undoes the change.
    """
    fake = Clock()
    monkeypatch.setattr(worker_heartbeat.time, "monotonic", fake)
    return fake


# Creates a heartbeat that never sends anything.
@pytest.fixture
def heartbeat(unreachable_settings: Settings, clock: Clock) -> WorkerHeartbeat:
    """Return the heartbeat of a worker with a fast and a slow loop.

    Args:
        unreachable_settings: Settings with the usual limits.
        clock: The clock, which must be replaced first.
    """
    repository: Any = None
    return WorkerHeartbeat(
        repository,
        WorkerType.DISPATCH_WORKER,
        "a",
        {"fast": 1, "slow": 60},
        unreachable_settings,
    )


# Checks a new worker.
def test_new_worker_claims_no_success(heartbeat: WorkerHeartbeat) -> None:
    """Before the first round, there is nothing to report but the start."""
    assert heartbeat.describe() == HeartbeatReport(uptime_ms=0)


# Checks ordinary work.
def test_success_and_failure(heartbeat: WorkerHeartbeat, clock: Clock) -> None:
    """A problem belongs to its loop, and only this loop can clear it."""
    clock.now += 2
    heartbeat.succeeded("fast")
    heartbeat.failed("slow", "Redis unavailable")
    clock.now += 3

    report = heartbeat.describe()
    assert report == HeartbeatReport(
        uptime_ms=5000,
        last_success_age_ms=3000,
        problems={"slow": "Redis unavailable"},
        recent_errors=1,
    )

    heartbeat.succeeded("fast")
    assert heartbeat.describe().problems == {"slow": "Redis unavailable"}
    heartbeat.succeeded("slow")
    assert heartbeat.describe().problems == {}
    # The error itself is still mentioned for a while.
    assert heartbeat.describe().recent_errors == 1


# Checks that old errors are forgotten.
def test_errors_count_only_for_a_while(
    heartbeat: WorkerHeartbeat, clock: Clock
) -> None:
    """After five minutes, an error is no longer recent."""
    heartbeat.failed("fast", "Redis unavailable")
    clock.now += 200
    heartbeat.failed("fast", "Redis unavailable")
    assert heartbeat.describe().recent_errors == 2

    clock.now += 101
    assert heartbeat.describe().recent_errors == 1


# Checks that an endless series of errors has a limit.
def test_number_of_errors_is_limited(heartbeat: WorkerHeartbeat) -> None:
    """The memory does not grow with the number of failures."""
    for _ in range(500):
        heartbeat.failed("fast", "Redis unavailable")

    assert heartbeat.describe().recent_errors == 100


# Checks how a stuck loop is noticed.
def test_loop_without_progress_is_reported(
    heartbeat: WorkerHeartbeat, clock: Clock
) -> None:
    """The planned pause of a loop is not mistaken for being stuck."""
    clock.now += 121.5
    assert heartbeat.describe().problems == {"fast": STALLED}

    heartbeat.succeeded("fast")
    clock.now += 59
    heartbeat.succeeded("fast")
    assert heartbeat.describe().problems == {"slow": STALLED}

    heartbeat.succeeded("slow")
    assert heartbeat.describe().problems == {}


# Checks the last report.
def test_goodbye_says_so(heartbeat: WorkerHeartbeat) -> None:
    """Only the goodbye contains the mark of a planned stop."""
    assert heartbeat.describe().is_stopping is False
    assert heartbeat.describe(is_stopping=True).is_stopping is True


# Accepts every report and stores none.
class SilentRepository:
    """Replaces the repository, so that a test needs no Redis."""

    # Pretends to store a report.
    async def save(self, *_: object) -> None:
        """Do nothing."""


# Checks the file at which Docker looks.
async def test_alive_file_shows_whether_the_loops_work(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An outage of Redis is no reason to call the worker dead, but a stuck loop is."""
    # A loop counts as stuck after 0.3 seconds instead of two minutes. The clock of the
    # other tests cannot be used: asyncio needs a real one.
    monkeypatch.setattr(worker_heartbeat, "_STALL_MARGIN_SECONDS", 0.3)
    file = tmp_path / "alive"
    settings = unreachable_settings.model_copy(
        update={
            "worker_alive_file": str(file),
            "worker_heartbeat_interval_seconds": 0.01,
        }
    )
    repository: Any = SilentRepository()
    heartbeat = WorkerHeartbeat(
        repository, WorkerType.DISPATCH_WORKER, "a", {"fast": 0}, settings
    )

    async with heartbeat.reporting():
        await asyncio.sleep(0.05)
        assert file.exists()

        file.unlink()
        heartbeat.failed("fast", "Redis unavailable")
        await asyncio.sleep(0.05)
        assert file.exists()

        await asyncio.sleep(0.4)
        file.unlink()
        await asyncio.sleep(0.05)
        assert not file.exists()

        heartbeat.succeeded("fast")
        await asyncio.sleep(0.05)
        assert file.exists()


# Checks a folder that does not exist or cannot be written.
async def test_missing_folder_does_not_stop_the_reports(
    unreachable_settings: Settings, tmp_path: Path
) -> None:
    """The reports to Redis go on, whatever happens to the file."""
    reports = []

    # Counts the reports.
    class CountingRepository(SilentRepository):
        """Remembers what it was given."""

        # Remembers one report.
        async def save(self, *arguments: object) -> None:
            """Count this report.

            Args:
                *arguments: What the heartbeat wants to store.
            """
            reports.append(arguments)

    settings = unreachable_settings.model_copy(
        update={
            "worker_alive_file": str(tmp_path / "missing" / "alive"),
            "worker_heartbeat_interval_seconds": 0.01,
        }
    )
    repository: Any = CountingRepository()
    heartbeat = WorkerHeartbeat(
        repository, WorkerType.DISPATCH_WORKER, "a", {"fast": 1}, settings
    )

    async with heartbeat.reporting():
        await asyncio.sleep(0.1)

    assert len(reports) >= 3


# Checks the cost of the calls inside the loops.
def test_noting_a_round_is_cheap(heartbeat: WorkerHeartbeat) -> None:
    """Ten thousand rounds take far less time than a single query."""
    started = time.perf_counter()
    for _ in range(10_000):
        heartbeat.succeeded("fast")

    assert time.perf_counter() - started < 0.5
