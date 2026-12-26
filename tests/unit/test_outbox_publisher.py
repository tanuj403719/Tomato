"""Tests of the publisher's rules and its loop, without databases."""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import Settings
from app.core.retry import calculate_retry_delay
from app.db.postgres import is_postgres_outage
from app.exceptions.outbox import InvalidEventError
from app.repositories.outbox import ClaimedEvent
from app.schemas.dispatch import DispatchMessage
from app.services.outbox_publisher import BatchResult, build_message
from app.workers import outbox_publisher as worker
from app.workers.common import pause
from app.workers.outbox_publisher import run_loop

ORDER_ID = uuid.UUID("0d1b3e0a-54a5-4a6b-8f0e-0a5a4c3b2a19")
RESTAURANT_ID = uuid.UUID("5b1f4c6e-9c1f-4b7e-8d52-7f0f3f1f2e11")


# --- Retry delays ---


# Checks the growth and the limit.
@pytest.mark.parametrize(
    ("failures", "longest"),
    [(1, 1), (2, 2), (3, 4), (4, 8), (6, 32), (7, 60), (100, 60), (100_000, 60)],
)
def test_retry_delay_doubles_up_to_the_limit(failures: int, longest: float) -> None:
    """The delay is between three quarters of the expected value and all of it."""
    delays = [calculate_retry_delay(failures, 1, 60) for _ in range(200)]

    assert min(delays) >= longest * 0.75
    assert max(delays) <= longest
    # Jitter: 200 publishers would not all come back at the same moment.
    assert len(set(delays)) > 100


# --- Messages ---


# Builds an event as the repository returns it.
def make_event(**overrides: Any) -> ClaimedEvent:
    """Return a valid claimed event.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "id": uuid.uuid4(),
        "order_id": ORDER_ID,
        "event_type": "ORDER_READY_FOR_DISPATCH",
        "payload": {
            "order_id": str(ORDER_ID),
            "restaurant_id": str(RESTAURANT_ID),
        },
        "created_at": datetime(2026, 12, 25, 10, 30, 0, 123456, tzinfo=UTC),
        "attempt_count": 0,
        "was_abandoned": False,
    }
    return ClaimedEvent(**(values | overrides))


# Checks the exact format of a stream message.
def test_message_format() -> None:
    """All fields are text, and reading them back gives the same message."""
    event = make_event()

    message = build_message(event)

    fields = message.to_fields()
    assert fields == {
        "event_id": str(event.id),
        "event_type": "ORDER_READY_FOR_DISPATCH",
        "order_id": str(ORDER_ID),
        "restaurant_id": str(RESTAURANT_ID),
        "created_at": "2026-12-25T10:30:00.123456Z",
        "schema_version": "1",
    }
    assert DispatchMessage.model_validate(fields) == message


# Checks every kind of event that cannot be sent.
@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"event_type": "OTHER"}, "Unknown event type"),
        ({"payload": {}}, "Invalid payload: order_id, restaurant_id"),
        ({"payload": []}, "Invalid payload: not an object"),
        (
            {"payload": {"order_id": str(ORDER_ID), "restaurant_id": "private"}},
            "Invalid payload: restaurant_id",
        ),
        ({"order_id": uuid.uuid4()}, "Payload belongs to another order"),
    ],
)
def test_invalid_events_are_refused(overrides: dict[str, Any], reason: str) -> None:
    """The reason names the problem but repeats no value."""
    with pytest.raises(InvalidEventError) as caught:
        build_message(make_event(**overrides))

    assert str(caught.value) == reason


# --- The loop ---


# Checks which errors count as an outage.
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectionRefusedError(), True),
        (TimeoutError(), True),
        (asyncpg.CannotConnectNowError(), True),
        (PoolTimeoutError(), True),
        (DBAPIError("SELECT 1", {}, Exception()), True),
        (ProgrammingError("SELECT x", {}, Exception()), False),
        (RuntimeError(), False),
    ],
)
def test_outages_are_told_apart_from_mistakes(error: Exception, expected: bool) -> None:
    """Connection problems are outages; wrong SQL and bugs are not."""
    assert is_postgres_outage(error) is expected


# Replays prepared outcomes instead of using databases.
class ScriptedService:
    """Stands in for the publisher service.

    Attributes:
        outcomes: Result to return or error to raise, for each pass.
    """

    # Stores the script.
    def __init__(self, stop: asyncio.Event, *outcomes: BatchResult | Exception) -> None:
        """Create the service.

        Args:
            stop: Set when the script is over.
            *outcomes: One entry per pass.
        """
        self._stop = stop
        self.outcomes = list(outcomes)

    # Plays the next entry.
    async def publish_batch(self, _stop: asyncio.Event) -> BatchResult:
        """Return or raise the next outcome."""
        outcome = self.outcomes.pop(0)
        if not self.outcomes:
            self._stop.set()
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


# Checks how long the worker waits after each kind of pass.
async def test_pauses_depend_on_the_outcome(
    unreachable_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failures of any kind increase the pause, and a success resets it."""
    pauses: list[float] = []

    # Records the pause instead of waiting.
    async def record_pause(_stop: asyncio.Event, seconds: float) -> None:
        """Remember a pause.

        Args:
            _stop: Ignored.
            seconds: Requested length.
        """
        pauses.append(seconds)

    monkeypatch.setattr(worker, "pause", record_pause)
    stop = asyncio.Event()
    service = ScriptedService(
        stop,
        BatchResult(claimed=3),
        BatchResult(claimed=20),  # Full batch: no pause at all.
        BatchResult(claimed=5, is_redis_available=False),
        ConnectionRefusedError(),
        RuntimeError("bug"),
        BatchResult(claimed=0),
        ConnectionRefusedError(),
    )

    with caplog.at_level(logging.INFO):
        await run_loop(service, unreachable_settings, stop)

    expected = [(0.2, 0.2), (0.75, 1), (1.5, 2), (3, 4), (0.2, 0.2), (0.75, 1)]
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


# Checks an outage of Redis with little traffic.
async def test_empty_pass_does_not_end_a_redis_outage(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pause keeps growing until a message has really been sent."""
    pauses: list[float] = []

    # Records the pause instead of waiting.
    async def record_pause(_stop: asyncio.Event, seconds: float) -> None:
        """Remember a pause.

        Args:
            _stop: Ignored.
            seconds: Requested length.
        """
        pauses.append(seconds)

    monkeypatch.setattr(worker, "pause", record_pause)
    failed = BatchResult(claimed=1, is_redis_available=False)
    empty, sent = BatchResult(claimed=0), BatchResult(claimed=1)
    stop = asyncio.Event()

    await run_loop(
        ScriptedService(stop, failed, empty, failed, empty, failed, sent, failed),
        unreachable_settings,
        stop,
    )

    assert pauses[1] == pauses[3] == pauses[5] == 0.2
    assert 0.75 <= pauses[0] <= 1
    assert 1.5 <= pauses[2] <= 2
    assert 3 <= pauses[4] <= 4
    assert 0.75 <= pauses[6] <= 1


# Checks that waiting never delays the end of the worker.
async def test_pause_ends_at_once_when_stopped() -> None:
    """Stopping interrupts a pause of one minute immediately."""
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.05, stop.set)

    async with asyncio.timeout(1):
        await pause(stop, 60)

    assert stop.is_set()
