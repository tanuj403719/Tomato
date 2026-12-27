"""Signs of life of the background workers, stored in Redis.

Each worker process writes two things, always together:

- ``<prefix>:workers:<type>:<instance>``: its latest report, as JSON. Redis deletes it
  by itself if no newer one arrives in time.
- ``<prefix>:workers:<type>``: instance -> time of its latest report, in ms. This list
  remembers the workers of the last day. So "silent since 12:03" can be told apart from
  "never seen".

Reading never searches for keys: the list says which reports exist. Nothing here is
needed for the work itself. If all of it is lost, only the display is empty.
"""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Self

from redis.asyncio import Redis

# How long a worker is remembered after its last report.
_MEMORY_MS = 24 * 3600 * 1000
# A worker that crashes and restarts every second must not fill Redis.
_MAX_INSTANCES = 100

# KEYS: report, list. ARGV: report as JSON, its lifetime in ms, instance, memory of the
# list in ms, most instances in the list. Returns nothing.
#
# The time comes from Redis, like that of the rider positions. The clocks of the
# computers on which the workers run do not matter.
_SAVE_SCRIPT = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
redis.call('ZADD', KEYS[2], now, ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now - ARGV[4])
redis.call('ZREMRANGEBYRANK', KEYS[2], 0, -1 - ARGV[5])
redis.call('PEXPIRE', KEYS[2], ARGV[4])
"""


# Lists the kinds of background workers.
class WorkerType(StrEnum):
    """A program that runs beside the API."""

    OUTBOX_PUBLISHER = "outbox-publisher"
    DISPATCH_WORKER = "dispatch-worker"


# Describes what a worker says about itself.
@dataclass(frozen=True)
class HeartbeatReport:
    """One report.

    It contains ages instead of dates, because only Redis knows the time that counts.
    Problems are short fixed texts. The message of an error is never included: it may
    contain addresses or data.

    Attributes:
        uptime_ms: How long the process has been running.
        last_success_age_ms: Time since any of its loops last finished a round without
            an error. None if that has not happened yet.
        problems: Loop -> what is wrong with it at the moment. Empty if all is well.
        recent_errors: Failed rounds within the last minutes.
        is_stopping: True in the last report of a worker that was asked to stop.
    """

    uptime_ms: int
    last_success_age_ms: int | None = None
    problems: Mapping[str, str] = field(default_factory=dict)
    recent_errors: int = 0
    is_stopping: bool = False

    # Reads a report from Redis.
    @classmethod
    def from_json(cls, text: str) -> Self:
        """Build a report from its stored form.

        During an update, old and new workers run side by side. Fields that this version
        does not know are therefore ignored.

        Args:
            text: Value stored by ``WorkerHeartbeatRepository.save``.
        """
        values: dict[str, Any] = json.loads(text)
        known = cls.__dataclass_fields__.keys() & values.keys()
        return cls(**{name: values[name] for name in known})


# Describes one worker process.
@dataclass(frozen=True)
class WorkerInstance:
    """What Redis knows about a worker.

    Attributes:
        id: Random name of the process. A restarted worker has a new one.
        last_heartbeat_at: When its latest report arrived.
        report: That report, or None if it has expired. The worker may have crashed, be
            frozen, or be unable to reach Redis. Nobody can tell which.
    """

    id: str
    last_heartbeat_at: datetime
    report: HeartbeatReport | None


# Reads and writes the reports.
class WorkerHeartbeatRepository:
    """Redis operations on heartbeats."""

    # Stores the client and prepares the script.
    def __init__(self, redis: Redis, key_prefix: str) -> None:
        """Create the repository.

        Args:
            redis: Client of the worker or of the API.
            key_prefix: Start of every key name.
        """
        self._redis = redis
        self._prefix = f"{key_prefix}:workers"
        self._save = redis.register_script(_SAVE_SCRIPT)

    # Stores one report.
    async def save(
        self,
        worker_type: WorkerType,
        instance_id: str,
        report: HeartbeatReport,
        ttl_seconds: float,
    ) -> None:
        """Replace the report of a worker with a newer one.

        Args:
            worker_type: Kind of worker.
            instance_id: Name of the process.
            report: What it says about itself.
            ttl_seconds: How long the report counts. A goodbye is kept for as long as
                the worker is remembered, because nothing follows it.
        """
        lifetime_ms = _MEMORY_MS if report.is_stopping else int(ttl_seconds * 1000)
        await self._save(
            keys=[
                self._report_key(worker_type, instance_id),
                self._list_key(worker_type),
            ],
            args=[
                json.dumps(asdict(report)),
                lifetime_ms,
                instance_id,
                _MEMORY_MS,
                _MAX_INSTANCES,
            ],
        )

    # Reads everything that is known about all workers.
    async def load(self) -> dict[WorkerType, list[WorkerInstance]]:
        """Load the workers of the last day with two round trips.

        Returns:
            For each kind the known processes, the one that reported last at the front.
            A kind without any process has an empty list.
        """
        async with self._redis.pipeline(transaction=False) as pipeline:
            for worker_type in WorkerType:
                pipeline.zrange(
                    self._list_key(worker_type), 0, -1, desc=True, withscores=True
                )
            lists = await pipeline.execute()
        found = [
            (worker_type, instance_id, seen_ms)
            for worker_type, entries in zip(WorkerType, lists, strict=True)
            for instance_id, seen_ms in entries
        ]
        result: dict[WorkerType, list[WorkerInstance]] = {
            kind: [] for kind in WorkerType
        }
        if not found:
            return result
        reports = await self._redis.mget(
            [self._report_key(kind, instance_id) for kind, instance_id, _ in found]
        )
        for (kind, instance_id, seen_ms), text in zip(found, reports, strict=True):
            result[kind].append(
                WorkerInstance(
                    id=instance_id,
                    last_heartbeat_at=datetime.fromtimestamp(seen_ms / 1000, UTC),
                    report=HeartbeatReport.from_json(text) if text else None,
                )
            )
        return result

    # Names the key of a report.
    def _report_key(self, worker_type: WorkerType, instance_id: str) -> str:
        """Return the key under which a report is stored.

        Args:
            worker_type: Kind of worker.
            instance_id: Name of the process.
        """
        return f"{self._prefix}:{worker_type}:{instance_id}"

    # Names the key of a list.
    def _list_key(self, worker_type: WorkerType) -> str:
        """Return the key of the list of all workers of a kind.

        Args:
            worker_type: Kind of worker.
        """
        return f"{self._prefix}:{worker_type}"
