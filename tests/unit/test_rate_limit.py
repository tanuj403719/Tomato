"""Tests of the token bucket. The clock is a number that the test sets."""

import pytest

from app.core.rate_limit import BURST_SECONDS, RateLimiter


# Replaces the real clock.
class FakeClock:
    """A clock that only moves when a test says so."""

    # Starts at an arbitrary time.
    def __init__(self) -> None:
        """Create the clock."""
        self.now = 1000.0

    # Returns the time.
    def __call__(self) -> float:
        """Return the current time in seconds."""
        return self.now


# Provides a limiter with two coins per second, so ten fit into a bucket.
@pytest.fixture
def clock() -> FakeClock:
    """Return a clock for one test."""
    return FakeClock()


# Checks the burst.
def test_a_burst_is_allowed_and_then_refused(clock: FakeClock) -> None:
    """Ten requests at once are fine, the eleventh is not."""
    limiter = RateLimiter(2, clock)

    assert [limiter.take("rider") for _ in range(10)] == [0] * 10
    assert limiter.take("rider") == 1


# Checks the normal case.
def test_an_even_rate_is_never_refused(clock: FakeClock) -> None:
    """Whoever keeps to the rate can go on forever."""
    limiter = RateLimiter(2, clock)

    for _ in range(1000):
        assert limiter.take("rider") == 0
        clock.now += 0.5


# Checks the announced time.
def test_waiting_as_long_as_told_is_enough(clock: FakeClock) -> None:
    """After the returned number of seconds, there is a coin again."""
    limiter = RateLimiter(0.25, clock)
    assert limiter.take("rider") == 0

    wait_seconds = limiter.take("rider")
    clock.now += wait_seconds - 0.5
    assert limiter.take("rider") > 0
    clock.now += 0.5

    assert wait_seconds == 3
    assert limiter.take("rider") == 0


# Checks that impatience has no lasting effect.
def test_refused_requests_cost_nothing(clock: FakeClock) -> None:
    """A client that keeps asking gets the next coin as early as a patient one."""
    limiter = RateLimiter(1, clock)
    while limiter.take("rider") == 0:
        pass
    for _ in range(100):
        clock.now += 0.009
        assert limiter.take("rider") == 1

    clock.now += 0.2

    assert limiter.take("rider") == 0


# Checks that nobody pays for somebody else.
def test_every_key_has_its_own_bucket(clock: FakeClock) -> None:
    """If one rider is refused, others are not affected."""
    limiter = RateLimiter(1, clock)
    while limiter.take("rider 1") == 0:
        pass

    assert limiter.take("rider 2") == 0


# Checks that the memory stays small.
def test_quiet_visitors_are_forgotten(clock: FakeClock) -> None:
    """Buckets that are full again disappear, and the others stay."""
    limiter = RateLimiter(1, clock)
    for number in range(1000):
        limiter.take(number)
    clock.now += BURST_SECONDS + 1

    limiter.take("rider")
    assert list(limiter._buckets) == ["rider"]

    # Somebody who is still being refused must not be forgotten.
    while limiter.take("greedy") == 0:
        pass
    clock.now += 0.5
    limiter._remove_full(clock.now)
    assert limiter.take("greedy") > 0
