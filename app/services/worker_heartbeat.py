"""The part of a background worker that tells others how it is doing."""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

from app.core.config import Settings
from app.repositories.worker_heartbeats import (
    HeartbeatReport,
    WorkerHeartbeatRepository,
    WorkerType,
)

logger = logging.getLogger(__name__)

STALLED = "No progress"

# Longest time for sending one report. Also the longest delay of a shutdown.
_SEND_TIMEOUT_SECONDS = 2
# Errors older than this are no longer counted.
_ERROR_WINDOW_SECONDS = 300
# A loop without a finished round for this long, beyond its planned pause, is stuck. It
# is longer than every pause after a failure, so waiting is not mistaken for that.
_STALL_MARGIN_SECONDS = 120


# Collects how a worker is doing and reports it regularly.
class WorkerHeartbeat:
    """Sends a report every few seconds, beside the real work.

    The loops of the worker call ``succeeded`` and ``failed``. Both only change numbers
    in memory, so they cost nothing, however often they are called. A task of its own
    sends the summary.

    The work never depends on it. If Redis does not answer, the report is dropped, the
    worker goes on, and the display says that nothing was heard.
    """

    # Stores who reports, and to whom.
    def __init__(
        self,
        repository: WorkerHeartbeatRepository,
        worker_type: WorkerType,
        instance_id: str,
        planned_pauses: Mapping[str, float],
        settings: Settings,
    ) -> None:
        """Create the reporter.

        Args:
            repository: Destination of the reports.
            worker_type: Kind of worker.
            instance_id: Random name of this process.
            planned_pauses: Name of each loop -> its longest pause without work, in
                seconds. A loop that is silent for much longer is stuck.
            settings: Settings with the ``worker_heartbeat_...`` values.
        """
        self._repository = repository
        self._type = worker_type
        self._id = instance_id
        self._planned_pauses = planned_pauses
        self._interval = settings.worker_heartbeat_interval_seconds
        self._ttl = settings.worker_heartbeat_ttl_seconds
        self._alive_file = settings.worker_alive_file
        # monotonic() never jumps, unlike the clock on the wall.
        self._started_at = time.monotonic()
        self._last_success_at: float | None = None
        self._last_round_at = dict.fromkeys(planned_pauses, self._started_at)
        self._problems: dict[str, str] = {}
        # Limited, so an endless series of failures cannot fill the memory.
        self._errors: deque[float] = deque(maxlen=100)
        self._is_failing = False

    # Notes that a loop works.
    def succeeded(self, loop: str) -> None:
        """Remember that a round ended without an error, whether or not it found work.

        Args:
            loop: Name of the loop.
        """
        self._last_success_at = self._last_round_at[loop] = time.monotonic()
        self._problems.pop(loop, None)

    # Notes that a loop has a problem.
    def failed(self, loop: str, problem: str) -> None:
        """Remember that a round failed. The next good round of this loop clears it.

        Args:
            loop: Name of the loop.
            problem: Short fixed text such as "Redis unavailable". Never the message of
                an error, which may contain private data.
        """
        self._last_round_at[loop] = time.monotonic()
        self._problems[loop] = problem
        self._errors.append(self._last_round_at[loop])

    # Reports for as long as the worker runs.
    @asynccontextmanager
    async def reporting(self) -> AsyncIterator[None]:
        """Send reports while the block runs, and say goodbye at the end.

        The goodbye is what tells a planned stop from a crash. After a crash there is
        none, and the last report simply expires.
        """
        task = asyncio.create_task(self._send_regularly())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await self._send(self.describe(is_stopping=True))

    # Summarizes the current state.
    def describe(self, *, is_stopping: bool = False) -> HeartbeatReport:
        """Build the next report.

        Args:
            is_stopping: Whether it is the last one.
        """
        now = time.monotonic()
        problems = dict(self._problems)
        for loop, pause in self._planned_pauses.items():
            # This task shares its thread with the loops but does not wait for them. So
            # it can still report when one of them hangs.
            if now - self._last_round_at[loop] > pause + _STALL_MARGIN_SECONDS:
                problems[loop] = STALLED
        last_success = self._last_success_at
        return HeartbeatReport(
            uptime_ms=int((now - self._started_at) * 1000),
            last_success_age_ms=(
                None if last_success is None else int((now - last_success) * 1000)
            ),
            problems=problems,
            recent_errors=sum(now - at <= _ERROR_WINDOW_SECONDS for at in self._errors),
            is_stopping=is_stopping,
        )

    # Repeats the report.
    async def _send_regularly(self) -> None:
        """Send a report at once, and then after each pause, until cancelled."""
        while True:
            report = self.describe()
            self._mark_alive(report)
            await self._send(report)
            await asyncio.sleep(self._interval)

    # Gives the health check of the container something to look at.
    def _mark_alive(self, report: HeartbeatReport) -> None:
        """Renew the date of the file ``WORKER_ALIVE_FILE``, if there is one.

        An outage of PostgreSQL or Redis does not count as a problem here. The worker
        waits for them, and a new one could do nothing else. Only a loop that is stuck
        lets the file grow old.

        Args:
            report: The current state.
        """
        if not self._alive_file or STALLED in report.problems.values():
            return
        # A folder that cannot be written must not stop the reports, let alone the work.
        with contextlib.suppress(OSError):
            Path(self._alive_file).touch()

    # Sends one report, or gives up.
    async def _send(self, report: HeartbeatReport) -> None:
        """Try to store a report. No failure leaves this method.

        Args:
            report: What to store.
        """
        details = {"worker_type": self._type.value, "worker": self._id}
        try:
            async with asyncio.timeout(_SEND_TIMEOUT_SECONDS):
                await self._repository.save(self._type, self._id, report, self._ttl)
        # Whatever went wrong: observing must never stop the work that is observed.
        except Exception as error:  # noqa: BLE001
            # Only the first failure of a series, or an outage would fill the log.
            if not self._is_failing:
                logger.warning(
                    "Heartbeat not sent",
                    extra=details | {"error_type": type(error).__name__},
                )
            self._is_failing = True
            return
        if self._is_failing:
            logger.info("Heartbeats arrive again", extra=details)
        self._is_failing = False
