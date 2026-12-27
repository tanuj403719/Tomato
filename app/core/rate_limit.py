"""Limits on how often somebody may do something, kept in the memory of this process.

This is a *token bucket*. Imagine a bucket with room for ten coins. Every request costs
one coin, and two new ones fall in every second until the bucket is full:

- Somebody who sends two requests per second can go on forever.
- After a pause, ten requests at once are fine. Real people click in bursts.
- Whoever sends more finds the bucket empty and has to wait for the next coin.

The limits protect the server from single visitors who ask too much. They are no part of
any business rule: how many orders a rider may carry is decided in PostgreSQL.

Why not in Redis? These limits are checked with almost every request of a demonstration.
In memory that takes a microsecond, needs no connection and cannot fail. The price:
every API process has buckets of its own, so with two processes twice as much is
possible. That is still a limit.
"""

import math
import time
from collections.abc import Callable, Hashable

# A bucket holds the coins of this many seconds. So this is also how long somebody who
# has used up everything needs to wait until everything is possible again.
BURST_SECONDS = 5


# Decides who may continue and who has to wait.
class RateLimiter:
    """One bucket for everybody who shows up.

    There is no lock. FastAPI runs all requests of a process in one thread, and nothing
    here waits, so no two requests can look into the same bucket at the same time.
    """

    # Remembers the rules.
    def __init__(
        self, per_second: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Create the limiter without any buckets.

        Args:
            per_second: New coins per second, which is the highest rate in the long run.
            clock: Returns the current time in seconds. Tests pass their own. The
                default never jumps, even if somebody sets the clock of the computer.
        """
        self._per_second = per_second
        # At least one coin fits, or nobody could ever do anything.
        self._capacity = max(1.0, per_second * BURST_SECONDS)
        self._clock = clock
        # Who -> number of coins, and when they were counted.
        self._buckets: dict[Hashable, tuple[float, float]] = {}
        self._cleaned_at = clock()

    # Handles one request.
    def take(self, key: Hashable) -> int:
        """Take one coin out of a bucket.

        Nobody has to refill the buckets regularly. It is enough to calculate, at the
        next request, how many coins have fallen in since the last one.

        Args:
            key: Whose bucket it is, for example the ID of a rider.

        Returns:
            0 if there was a coin. Otherwise the full seconds until there is one again,
            at least 1. A refused request costs nothing.
        """
        now = self._clock()
        if now - self._cleaned_at > BURST_SECONDS:
            self._remove_full(now)
        coins, counted_at = self._buckets.get(key, (self._capacity, now))
        coins = min(self._capacity, coins + (now - counted_at) * self._per_second)
        if coins < 1:
            self._buckets[key] = (coins, now)
            return max(1, math.ceil((1 - coins) / self._per_second))
        self._buckets[key] = (coins - 1, now)
        return 0

    # Keeps the memory small.
    def _remove_full(self, now: float) -> None:
        """Forget everybody whose bucket is full again.

        A full bucket and no bucket mean the same, so nothing is lost. Every bucket is
        full after ``BURST_SECONDS`` without a request. So the list only ever contains
        those who were here a moment ago, however many visitors there have been.

        Args:
            now: Current time.
        """
        self._buckets = {
            key: (coins, counted_at)
            for key, (coins, counted_at) in self._buckets.items()
            if coins + (now - counted_at) * self._per_second < self._capacity
        }
        self._cleaned_at = now
