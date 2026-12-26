"""Tests of the dispatch worker's rules and loops, without databases."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

import pytest

from app.core.config import Settings
from app.exceptions.dispatch import InvalidMessageError, RedisUnavailableError
from app.schemas.dispatch import DispatchMessage
from app.services.dispatch_consumer import parse_message, read_event_id
from app.workers import dispatch_worker as worker
from app.workers.common import pause
from app.workers.dispatch_worker import run_loop

MESSAGE = DispatchMessage(
    event_id=uuid.UUID("0d1b3e0a-54a5-4a6b-8f0e-0a5a4c3b2a19"),
    event_type="ORDER_READY_FOR_DISPATCH",
    order_id=uuid.UUID("5b1f4c6e-9c1f-4b7e-8d52-7f0f3f1f2e11"),
    restaurant_id=uuid.UUID("7c2f4c6e-9c1f-4b7e-8d52-7f0f3f1f2e22"),
    created_at=datetime(2026, 12, 25, 10, 30, tzinfo=UTC),
)


# --- Messages ---


# Checks that both sides agree about the format.
def test_published_message_is_understood() -> None:
    """The worker reads exactly what the publisher writes."""
    assert parse_message(MESSAGE.to_fields()) == MESSAGE


# Checks that additions do not break older workers.
def test_additional_fields_are_ignored() -> None:
    """A new field within the same version is no reason to refuse a message."""
    assert parse_message(MESSAGE.to_fields() | {"priority": "1"}) == MESSAGE


# Checks everything that cannot be understood.
@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, "Unsupported schema version"),
        ({"schema_version": "2"}, "Unsupported schema version"),
        (
            {"schema_version": "1"},
            "Invalid fields: created_at, event_id, event_type, order_id, restaurant_id",
        ),
        (MESSAGE.to_fields() | {"order_id": "SECRET"}, "Invalid fields: order_id"),
        (MESSAGE.to_fields() | {"event_type": "SECRET"}, "Unknown event type"),
    ],
)
def test_unknown_formats_are_refused(fields: dict[str, str], reason: str) -> None:
    """The reason names fields but repeats no value."""
    with pytest.raises(InvalidMessageError) as caught:
        parse_message(fields)

    assert str(caught.value) == reason


# Checks the ID that is recorded for broken messages.
def test_event_id_is_read_if_possible() -> None:
    """Anything that is not a UUID counts as missing."""
    assert read_event_id(MESSAGE.to_fields()) == MESSAGE.event_id
    assert read_event_id({"event_id": "SECRET"}) is None
    assert read_event_id({}) is None


# --- The loops ---


# Plays prepared outcomes and records the pauses between them.
async def play(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, *outcomes: bool | Exception
) -> list[float]:
    """Run a loop until the outcomes are used up.

    Args:
        monkeypatch: Pytest helper that undoes changes.
        settings: Settings with the default delays.
        *outcomes: Result to return or error to raise, for each round.

    Returns:
        The requested pauses. Nothing really waits.
    """
    pauses: list[float] = []
    remaining = list(outcomes)
    stop = asyncio.Event()

    # Records the pause instead of waiting.
    async def record_pause(
        _stop: asyncio.Event, seconds: float, _wake: asyncio.Event | None = None
    ) -> None:
        """Remember a pause.

        Args:
            _stop: Ignored.
            seconds: Requested length.
            _wake: Ignored.
        """
        pauses.append(seconds)

    # Plays the next entry.
    async def work(_stop: asyncio.Event) -> bool:
        """Return or raise the next outcome."""
        outcome = remaining.pop(0)
        if not remaining:
            stop.set()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(worker, "pause", record_pause)
    await run_loop("test", work, settings, stop)
    return pauses


# Checks how long a loop waits after each kind of round.
async def test_pauses_depend_on_the_outcome(
    unreachable_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failures of any kind increase the pause, and a success resets it."""
    with caplog.at_level(logging.INFO):
        pauses = await play(
            monkeypatch,
            unreachable_settings,
            True,  # Work was done, so look for more at once.
            False,
            RedisUnavailableError("TimeoutError"),
            ConnectionRefusedError(),
            RuntimeError("bug"),
            True,
            ConnectionRefusedError(),
        )

    expected = [(0.5, 0.5), (0.75, 1), (1.5, 2), (3, 4), (0.75, 1)]
    assert len(pauses) == len(expected)
    for seconds, (shortest, longest) in zip(pauses, expected, strict=True):
        assert shortest <= seconds <= longest
    assert [record.message for record in caplog.records] == [
        "Redis unavailable, pausing",
        "PostgreSQL unavailable, pausing",
        "Unexpected error",
        "Unexpected error, pausing",
        "PostgreSQL unavailable, pausing",
    ]
    assert caplog.records[0].error_type == "TimeoutError"


# Checks an outage of Redis with little work.
async def test_empty_round_does_not_end_a_redis_outage(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pause keeps growing until a search has really worked."""
    failed = RedisUnavailableError("ConnectionError")

    pauses = await play(
        monkeypatch, unreachable_settings, failed, False, failed, False, failed
    )

    assert pauses[1] == pauses[3] == 0.5
    assert 0.75 <= pauses[0] <= 1
    assert 1.5 <= pauses[2] <= 2
    assert 3 <= pauses[4] <= 4


# Checks the longest pause.
async def test_pauses_are_limited(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After many failures, the worker still tries about every 30 seconds."""
    pauses = await play(
        monkeypatch, unreachable_settings, *[ConnectionRefusedError()] * 20
    )

    assert 22.5 <= pauses[-1] <= 30


# Checks the signal for new work.
async def test_new_work_ends_the_pause(unreachable_settings: Settings) -> None:
    """The loop continues at once, also if the signal came during a round."""
    settings = unreachable_settings.model_copy(
        update={"dispatch_scheduler_poll_interval_seconds": 60}
    )
    stop, wake = asyncio.Event(), asyncio.Event()
    rounds: list[int] = []

    # Finds nothing, but notes that it was asked.
    async def work(_stop: asyncio.Event) -> bool:
        """Count the round, and send the signals of the test."""
        rounds.append(len(rounds))
        if len(rounds) == 1:
            wake.set()  # While the round is still running.
        elif len(rounds) == 2:
            asyncio.get_running_loop().call_later(0.01, wake.set)
        else:
            stop.set()
        return False

    async with asyncio.timeout(5):
        await run_loop("test", work, settings, stop, wake=wake)
    assert len(rounds) == 3


# Checks that the signal does not defeat the pauses after failures.
async def test_new_work_does_not_shorten_the_pause_after_a_failure(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """During an outage, new jobs must not cause attempts without a pause."""
    signals: list[asyncio.Event | None] = []
    stop, wake = asyncio.Event(), asyncio.Event()

    # Records what could end the pause.
    async def record_pause(
        _stop: asyncio.Event, _seconds: float, wake: asyncio.Event | None = None
    ) -> None:
        """Remember the signal.

        Args:
            _stop: Ignored.
            _seconds: Ignored.
            wake: Signal that would end the pause.
        """
        signals.append(wake)
        stop.set()

    # Fails.
    async def work(_stop: asyncio.Event) -> bool:
        """Report an outage."""
        raise RedisUnavailableError("ConnectionError")

    monkeypatch.setattr(worker, "pause", record_pause)
    await run_loop("test", work, unreachable_settings, stop, wake=wake)
    assert signals == [None]


# Checks loops with a rhythm of their own.
async def test_loop_can_have_its_own_interval(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repairs and cleanup pause for longer than the scheduler."""
    pauses: list[float] = []
    stop = asyncio.Event()

    # Records the pause and ends the loop.
    async def record_pause(
        _stop: asyncio.Event, seconds: float, _wake: asyncio.Event | None = None
    ) -> None:
        """Remember the length.

        Args:
            _stop: Ignored.
            seconds: Requested length.
            _wake: Ignored.
        """
        pauses.append(seconds)
        stop.set()

    # Finds nothing.
    async def work(_stop: asyncio.Event) -> bool:
        """Report that there is nothing to do."""
        return False

    monkeypatch.setattr(worker, "pause", record_pause)
    await run_loop("test", work, unreachable_settings, stop, 30)
    assert pauses == [30]


# Checks that pausing leaves nothing behind.
async def test_pause_leaves_no_tasks_behind() -> None:
    """Neither a signal nor the end of the time leaves a waiting task."""
    before = len(asyncio.all_tasks())
    stop, wake = asyncio.Event(), asyncio.Event()
    await pause(stop, 0.01, wake)
    wake.set()
    await pause(stop, 60, wake)
    assert not wake.is_set()
    await asyncio.sleep(0)
    assert len(asyncio.all_tasks()) == before
