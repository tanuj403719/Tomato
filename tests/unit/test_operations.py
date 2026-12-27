"""Tests of the calculations for the control center, without databases."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.pagination import encode_bookmark
from app.exceptions.orders import InvalidCursorError
from app.repositories.operations import ActivityPosition, OrderTimes
from app.services.operations import Timing, TimingName, summarize_timing

START = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


# Describes an order by the seconds at which things happened.
def make_times(
    ready: float | None = None,
    published: float | None = None,
    delivered: float | None = None,
) -> OrderTimes:
    """Return the stored times of an order that was placed at second zero.

    Args:
        ready: When it became READY.
        published: When its event was published.
        delivered: When it was delivered.
    """

    # Turns a number of seconds into a time.
    def at(seconds: float | None) -> datetime | None:
        """Return the time, or None if it has not happened.

        Args:
            seconds: Seconds after the order was placed.
        """
        return None if seconds is None else START + timedelta(seconds=seconds)

    return OrderTimes(
        created_at=START,
        ready_at=at(ready),
        published_at=at(published),
        first_offer_at=None,
        winning_offer_at=None,
        accepted_at=None,
        delivered_at=at(delivered),
    )


# Checks the three numbers of a stretch.
def test_timing_uses_only_finished_stretches() -> None:
    """Orders that have not reached the end are not counted as zero or as fast."""
    orders = [
        make_times(10, 10.25),
        make_times(10, 10.05),
        make_times(10, 11),
        make_times(10),
        make_times(),
    ]

    timing = summarize_timing(TimingName.READY_TO_PUBLISHED, orders)

    assert timing == Timing(TimingName.READY_TO_PUBLISHED, 3, 50, 250, 1000)


# Checks the middle of an even number of values.
def test_median_of_two_orders_is_their_middle() -> None:
    """Half of the orders are faster, half are slower."""
    orders = [make_times(delivered=10), make_times(delivered=20)]

    timing = summarize_timing(TimingName.CREATED_TO_DELIVERED, orders)

    assert (timing.shortest_ms, timing.median_ms, timing.longest_ms) == (
        10_000,
        15_000,
        20_000,
    )


# Checks that missing values are not made up.
@pytest.mark.parametrize("name", list(TimingName))
def test_timing_without_orders_is_unknown(name: TimingName) -> None:
    """Nothing was measured, so there is no duration, not even zero."""
    assert summarize_timing(name, []) == Timing(name, 0, None, None, None)


# Checks the bookmark of the timeline.
def test_position_survives_encoding() -> None:
    """Decoding returns exactly the same place, including microseconds."""
    position = ActivityPosition(START.replace(microsecond=678901), 3, uuid.uuid4())

    assert ActivityPosition.decode(position.encode()) == position


# Checks that arbitrary input never becomes a server error.
@pytest.mark.parametrize(
    "text",
    [
        "",
        "nonsense",
        "ä€",
        encode_bookmark(START.isoformat(), 1),
        encode_bookmark(START.isoformat(), uuid.uuid4()),
        encode_bookmark("yesterday", 1, uuid.uuid4()),
        encode_bookmark(START.isoformat(), "x", uuid.uuid4()),
        encode_bookmark(START.isoformat(), -1, uuid.uuid4()),
        encode_bookmark(START.isoformat(), 10**12, uuid.uuid4()),
        encode_bookmark(START.isoformat(), 1, "x"),
        encode_bookmark("0001-01-01T00:00:00+23:00", 1, uuid.uuid4()),
    ],
)
def test_invalid_position_is_refused(text: str) -> None:
    """Anything that we did not create is refused with our own error."""
    with pytest.raises(InvalidCursorError):
        ActivityPosition.decode(text)
