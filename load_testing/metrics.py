"""Collects durations and counts while a test runs."""

import math
from collections import Counter, defaultdict
from collections.abc import Collection
from typing import Any

# Each bucket of a histogram is 2 % wider than the one before it.
_GROWTH = math.log(1.02)
TIMEOUT = "timeout"
CONNECTION_ERROR = "connection error"


# Summarises any number of durations in little memory.
class Histogram:
    """Counts durations in narrow buckets instead of storing each of them.

    A percentile is therefore exact to about 1 %. In return, a test may run for
    hours. Average and maximum are exact.
    """

    # Starts without any value.
    def __init__(self) -> None:
        """Create an empty histogram."""
        self.count = 0
        self.total = 0.0
        self.largest = 0.0
        self._buckets: Counter[int] = Counter()

    # Adds a duration.
    def add(self, milliseconds: float) -> None:
        """Count one duration.

        Args:
            milliseconds: The duration. Less than a microsecond counts as one.
        """
        self.count += 1
        self.total += milliseconds
        self.largest = max(self.largest, milliseconds)
        self._buckets[round(math.log(max(milliseconds, 0.001)) / _GROWTH)] += 1

    # Finds the duration that a share of all values does not exceed.
    def percentile(self, percent: float) -> float | None:
        """Return a percentile in milliseconds, or None without values.

        Args:
            percent: For example 95: 95 % of the values are not larger.
        """
        if not self.count:
            return None
        wanted = math.ceil(self.count * percent / 100)
        seen = 0
        for bucket in sorted(self._buckets):
            seen += self._buckets[bucket]
            if seen >= wanted:
                return min(math.exp(bucket * _GROWTH), self.largest)
        return self.largest

    # Prepares the numbers for a report.
    def summary(self) -> dict[str, float | int | None]:
        """Return count, mean, percentiles and maximum in milliseconds."""
        return {
            "count": self.count,
            "mean": _round(self.total / self.count) if self.count else None,
            "p50": _round(self.percentile(50)),
            "p95": _round(self.percentile(95)),
            "p99": _round(self.percentile(99)),
            "max": _round(self.largest) if self.count else None,
        }


# Shortens a number for a report.
def _round(value: float | None) -> float | None:
    """Return a value with a sensible number of digits.

    Args:
        value: Number of milliseconds, or None.
    """
    return None if value is None else round(value, 2 if value < 100 else 1)


# Remembers how one kind of request went.
class _Operation:
    """Results of one kind of request during one stage."""

    # Starts without any request.
    def __init__(self) -> None:
        """Create empty counters."""
        self.durations = Histogram()
        self.results: Counter[str] = Counter()
        self.expected_rejections = 0
        self.succeeded = 0


# Collects everything that is measured on the side of the clients.
class Recorder:
    """Durations and counts, kept separately for each stage of a test.

    Attributes:
        stage: Name of the current stage. The harness changes it.
        counters: Things that are simply counted, over the whole test.
    """

    # Starts empty.
    def __init__(self) -> None:
        """Create a recorder."""
        self.stage = "warm-up"
        self.counters: Counter[str] = Counter()
        self._operations: defaultdict[tuple[str, str], _Operation] = defaultdict(
            _Operation
        )
        self._durations: defaultdict[tuple[str, str], Histogram] = defaultdict(
            Histogram
        )
        self._stage_counts: defaultdict[tuple[str, str], int] = defaultdict(int)

    # Records one finished request.
    def add_request(
        self,
        stage: str,
        operation: str,
        result: int | str,
        milliseconds: float,
        expected: Collection[int] = (),
    ) -> None:
        """Count a request and its duration.

        Args:
            stage: Stage in which it was sent.
            operation: Kind of request.
            result: HTTP status, ``TIMEOUT`` or ``CONNECTION_ERROR``.
            milliseconds: Time until the answer was complete.
            expected: Statuses such as 409 that are a correct answer here.
        """
        record = self._operations[stage, operation]
        record.results[str(result)] += 1
        record.durations.add(milliseconds)
        if isinstance(result, int) and result < 300:
            record.succeeded += 1
        elif result in expected:
            record.expected_rejections += 1

    # Records a duration that is not a request.
    def add_duration(self, name: str, milliseconds: float) -> None:
        """Count a duration in the current stage.

        Args:
            name: What took this long.
            milliseconds: The duration.
        """
        self._durations[self.stage, name].add(milliseconds)

    # Counts something in the current stage.
    def count(self, name: str, number: int = 1) -> None:
        """Count something, for the stage and for the whole test.

        Args:
            name: What happened.
            number: How often.
        """
        self.counters[name] += number
        self._stage_counts[self.stage, name] += number

    # Counts failed requests of a stage.
    def failure_share(self, stage: str) -> float:
        """Return the share of requests that failed unexpectedly.

        Args:
            stage: Name of the stage.
        """
        records = [r for (name, _), r in self._operations.items() if name == stage]
        total = sum(record.durations.count for record in records)
        good = sum(record.succeeded + record.expected_rejections for record in records)
        return (total - good) / total if total else 0.0

    # Reads one percentile while the test runs.
    def percentile(self, stage: str, operation: str, percent: float) -> float:
        """Return a percentile of a kind of request, or 0 without requests.

        Args:
            stage: Name of the stage.
            operation: Kind of request.
            percent: For example 95.
        """
        record = self._operations.get((stage, operation))
        return (record and record.durations.percentile(percent)) or 0.0

    # Prepares one stage for the report.
    def summary(self, stage: str, seconds: float) -> dict[str, Any]:
        """Return everything that was measured in a stage.

        Args:
            stage: Name of the stage.
            seconds: How long it lasted.
        """
        requests = {}
        for (name, operation), record in sorted(self._operations.items()):
            if name != stage:
                continue
            count = record.durations.count
            requests[operation] = {
                "attempted": count,
                "succeeded": record.succeeded,
                "expected_rejections": record.expected_rejections,
                "unexpected_failures": count
                - record.succeeded
                - record.expected_rejections,
                "timeouts": record.results[TIMEOUT],
                "per_second": round(count / seconds, 1),
                "statuses": dict(sorted(record.results.items())),
                "milliseconds": record.durations.summary(),
            }
        return {
            "seconds": round(seconds, 1),
            "requests": requests,
            "durations": {
                name: histogram.summary()
                for (where, name), histogram in sorted(self._durations.items())
                if where == stage
            },
            "counts": {
                name: number
                for (where, name), number in sorted(self._stage_counts.items())
                if where == stage
            },
        }
