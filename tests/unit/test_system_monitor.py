"""Tests of the judgement about workers and of shared answers."""

import asyncio
from datetime import UTC, datetime

import pytest

from app.repositories.worker_heartbeats import HeartbeatReport, WorkerInstance
from app.services.system_monitor import (
    WorkerState,
    _SharedReading,
    judge_group,
    judge_instance,
)

NOW = datetime(2026, 12, 26, tzinfo=UTC)
RUNNING = HeartbeatReport(1)
DEGRADED = HeartbeatReport(1, problems={"consumer": "Redis unavailable"})
STOPPED = HeartbeatReport(1, is_stopping=True)
SILENT = None


# Checks one process.
@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (RUNNING, WorkerState.RUNNING),
        (DEGRADED, WorkerState.DEGRADED),
        (STOPPED, WorkerState.STOPPED),
        (SILENT, WorkerState.SILENT),
        # Whoever says goodbye has stopped, whatever was wrong before.
        (
            HeartbeatReport(1, problems={"consumer": "x"}, is_stopping=True),
            WorkerState.STOPPED,
        ),
    ],
)
def test_state_of_a_process(
    report: HeartbeatReport | None, expected: WorkerState
) -> None:
    """The latest report decides, and a missing one is not called a stop."""
    assert judge_instance(WorkerInstance("a", NOW, report)) is expected


# Checks several processes together.
@pytest.mark.parametrize(
    ("reports", "expected"),
    [
        ([], WorkerState.NOT_SEEN),
        ([RUNNING, SILENT, STOPPED], WorkerState.RUNNING),
        ([STOPPED, RUNNING], WorkerState.RUNNING),
        ([RUNNING, DEGRADED], WorkerState.DEGRADED),
        ([SILENT, STOPPED], WorkerState.SILENT),
        ([STOPPED, SILENT], WorkerState.STOPPED),
    ],
)
def test_state_of_a_group(
    reports: list[HeartbeatReport | None], expected: WorkerState
) -> None:
    """If nobody works, the one that reported last tells how it ended."""
    group = [WorkerInstance(str(i), NOW, report) for i, report in enumerate(reports)]

    assert judge_group(group) is expected


# Checks that many callers cause one question.
async def test_simultaneous_callers_share_one_answer() -> None:
    """Whoever comes while the question is being asked waits for the same answer."""
    calls = 0

    # Imitates a slow query.
    async def read() -> int:
        """Return the number of this call."""
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return calls

    shared = _SharedReading(read, max_age_seconds=60)

    assert await asyncio.gather(*(shared.get() for _ in range(20))) == [1] * 20
    assert await shared.get() == 1


# Checks that an answer does not live forever.
async def test_old_answers_are_replaced() -> None:
    """After its time, the next caller asks again."""
    answers = iter([1, 2])

    # Imitates a query whose result changes.
    async def read() -> int:
        """Return the next answer."""
        return next(answers)

    shared = _SharedReading(read, max_age_seconds=0)

    assert [await shared.get(), await shared.get()] == [1, 2]
