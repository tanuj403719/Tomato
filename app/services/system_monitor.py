"""How the workers and the queues of the whole system are doing."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.postgres import is_postgres_outage, read_only_transaction
from app.repositories.redis_streams import DispatchStreamMonitor, StreamState
from app.repositories.system_metrics import DatabaseMetrics, SystemMetricsRepository
from app.repositories.worker_heartbeats import (
    WorkerHeartbeatRepository,
    WorkerInstance,
    WorkerType,
)

logger = logging.getLogger(__name__)


# Lists what can be said about a worker.
class WorkerState(StrEnum):
    """What we know about a worker, and nothing more than that.

    - RUNNING: it reports regularly, and nothing is wrong.
    - DEGRADED: it reports regularly, and says that something is wrong.
    - STOPPED: it has said goodbye. Only then do we know that it was stopped.
    - SILENT: its reports have ended without a goodbye. It may have crashed, be frozen,
      or be unable to reach Redis.
    - NOT_SEEN: no such worker has reported within the last day.
    - UNKNOWN: Redis cannot be asked. The worker may be perfectly well.
    """

    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    SILENT = "SILENT"
    NOT_SEEN = "NOT_SEEN"
    UNKNOWN = "UNKNOWN"


# Describes all processes of one kind together.
@dataclass(frozen=True)
class WorkerStatus:
    """The state of one kind of worker.

    Attributes:
        type: Kind of worker.
        state: The state of the whole group, see ``judge_group``.
        instances: Every process of the last day, the one that reported last at the
            front.
    """

    type: WorkerType
    state: WorkerState
    instances: Sequence[WorkerInstance] = ()


# Describes all workers at one moment.
@dataclass(frozen=True)
class WorkerReading:
    """The state of every kind of worker, and when it was read."""

    checked_at: datetime
    workers: Sequence[WorkerStatus]


# Describes all queues at one moment.
@dataclass(frozen=True)
class QueueReading:
    """The queues of the whole system.

    Attributes:
        checked_at: When they were read.
        database: The queues in PostgreSQL, or None if it could not be asked.
        stream: The stream in Redis, or None if it could not be asked.
    """

    checked_at: datetime
    database: DatabaseMetrics | None
    stream: StreamState | None


# Decides what one process is doing.
def judge_instance(instance: WorkerInstance) -> WorkerState:
    """Return the state of a single worker process.

    Args:
        instance: What Redis knows about it.
    """
    if instance.report is None:
        return WorkerState.SILENT
    if instance.report.is_stopping:
        return WorkerState.STOPPED
    return WorkerState.DEGRADED if instance.report.problems else WorkerState.RUNNING


# Decides what a group of processes is doing.
def judge_group(instances: Sequence[WorkerInstance]) -> WorkerState:
    """Return the state of all processes of one kind together.

    A stopped or silent process does not matter as long as another one works: that is
    what a restart looks like.

    Args:
        instances: The processes, the one that reported last at the front.
    """
    states = [judge_instance(instance) for instance in instances]
    for state in (WorkerState.DEGRADED, WorkerState.RUNNING):
        if state in states:
            return state
    return states[0] if states else WorkerState.NOT_SEEN


# Keeps an answer for a short time.
class _SharedReading[T]:
    """Asks an expensive question at most once every few seconds.

    All callers share the answer. If several arrive while the question is being asked,
    they wait for the same answer instead of asking again.
    """

    # Stores the question.
    def __init__(
        self, read: Callable[[], Awaitable[T]], max_age_seconds: float
    ) -> None:
        """Create an empty store.

        Args:
            read: Asks the question. It must not fail.
            max_age_seconds: How long an answer is reused.
        """
        self._read = read
        self._max_age = max_age_seconds
        self._lock = asyncio.Lock()
        self._value: T | None = None
        self._read_at = 0.0

    # Returns the current answer.
    async def get(self) -> T:
        """Return the latest answer, or ask again if it is too old."""
        async with self._lock:
            is_old = time.monotonic() - self._read_at >= self._max_age
            if self._value is None or is_old:
                self._value = await self._read()
                self._read_at = time.monotonic()
            return self._value


# Watches the system from outside.
class SystemMonitor:
    """Reads heartbeats and queues, and never changes anything.

    The API creates one of these per process. A source that does not answer in time is
    reported as unavailable. It is never replaced by zeros, because "nothing is waiting"
    and "nobody knows" are opposite messages.

    Workers and queues are kept apart on purpose. Visitors of a demonstration may see
    the state of the workers, because it belongs to nobody. The queues contain the
    traffic of everybody, so only operators may see them.
    """

    # Stores the sources and prepares the shared answers.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        heartbeats: WorkerHeartbeatRepository,
        stream: DispatchStreamMonitor,
        timeout_seconds: float,
        max_age_seconds: float,
    ) -> None:
        """Create the monitor.

        Args:
            session_factory: Creates one session for each reading.
            heartbeats: Reports of the workers.
            stream: State of the dispatch stream.
            timeout_seconds: Longest time each source may take.
            max_age_seconds: How long an answer is reused.
        """
        self._session_factory = session_factory
        self._heartbeats = heartbeats
        self._stream = stream
        self._timeout = timeout_seconds
        self._workers = _SharedReading(self._load_workers, max_age_seconds)
        self._queues = _SharedReading(self._load_queues, max_age_seconds)

    # Reports the workers.
    async def read_workers(self) -> WorkerReading:
        """Return the state of every kind of worker. Never fails."""
        return await self._workers.get()

    # Reports the queues.
    async def read_queues(self) -> QueueReading:
        """Return the queues of all users together. Only for operators. Never fails."""
        return await self._queues.get()

    # Asks for the heartbeats.
    async def _load_workers(self) -> WorkerReading:
        """Read all heartbeats and judge them."""
        found: Mapping[WorkerType, Sequence[WorkerInstance]] | None = None
        try:
            async with asyncio.timeout(self._timeout):
                found = await self._heartbeats.load()
        # TimeoutError is a kind of OSError.
        except (RedisError, OSError) as error:
            self._log_outage("redis", error)
        return WorkerReading(
            checked_at=datetime.now(UTC),
            workers=[
                WorkerStatus(kind, WorkerState.UNKNOWN)
                if found is None
                else WorkerStatus(kind, judge_group(found[kind]), found[kind])
                for kind in WorkerType
            ],
        )

    # Asks both servers for their queues.
    async def _load_queues(self) -> QueueReading:
        """Read PostgreSQL and Redis at the same time, each with its own time limit."""
        database, stream = await asyncio.gather(
            self._load_database(), self._load_stream()
        )
        return QueueReading(datetime.now(UTC), database, stream)

    # Asks PostgreSQL.
    async def _load_database(self) -> DatabaseMetrics | None:
        """Return the queues in PostgreSQL, or None if it does not answer."""
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._session_factory() as session,
                read_only_transaction(session),
            ):
                return await SystemMetricsRepository(session).read()
        except Exception as error:
            # Mistakes in our code must not look like an outage.
            if not is_postgres_outage(error):
                raise
            self._log_outage("postgres", error)
            return None

    # Asks Redis.
    async def _load_stream(self) -> StreamState | None:
        """Return the state of the stream, or None if Redis does not answer."""
        try:
            async with asyncio.timeout(self._timeout):
                return await self._stream.read()
        except (RedisError, OSError) as error:
            self._log_outage("redis", error)
            return None

    # Reports a source without an answer.
    @staticmethod
    def _log_outage(source: str, error: Exception) -> None:
        """Log which source is missing, without the text of the error.

        Args:
            source: Name of the server.
            error: What went wrong. Its text may contain an address.
        """
        logger.warning(
            "Monitoring source unavailable",
            extra={"dependency": source, "error_type": type(error).__name__},
        )
