"""Watches how much of the computer a test uses."""

import asyncio
import json
import os
import re
import statistics
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import asyncpg
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from load_testing.checks import find_violations, read_backlog
from load_testing.environment import PROJECT

_SAMPLE_SECONDS = 2
# These cost more, so they are measured less often.
_FILE_SECONDS = 10
_CHECK_SECONDS = 10
_UNITS = {"B": 1 / 2**20, "KiB": 1 / 2**10, "MiB": 1, "GiB": 2**10}


# Runs a command and returns what it prints.
async def _read_command(*command: str) -> str:
    """Return the output of a short command, without blocking the harness.

    Args:
        *command: Program and arguments.
    """
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    output, _ = await process.communicate()
    return output.decode()


# Reads the CPU time that ps prints.
def parse_cpu_time(text: str) -> float:
    """Convert ``[days-][hours:]minutes:seconds`` into seconds.

    Args:
        text: For example ``1:02.50`` or ``1-02:03:04``.
    """
    days, _, rest = text.rpartition("-")
    seconds = 0.0
    for part in rest.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds + 86400 * int(days or 0)


# Collects measurements in the background.
class Monitor:
    """Takes a sample every two seconds, and checks correctness every ten.

    CPU is given in percent of one core. The computer has eight cores, so 800 % would
    be everything.

    Attributes:
        violations: Broken guarantees that were seen during the test.
        checks: How often all guarantees were checked.
        memory_pressure: Highest warning level of macOS: 1 normal, 2 warning,
            4 critical.
        latest: Newest value of everything that is measured.
    """

    # Stores what to watch.
    def __init__(
        self,
        database: asyncpg.Connection,
        redis: Redis,
        settings: Settings,
        read_process_ids: Callable[[], Mapping[str, int]],
        read_values: Callable[[], Mapping[str, float]],
    ) -> None:
        """Create the monitor.

        Args:
            database: Connection used by the monitor alone.
            redis: Client for the Redis of the load tests.
            settings: Settings of the test run.
            read_process_ids: Returns the programs that run now.
            read_values: Returns further numbers, such as open streams.
        """
        self.violations: dict[str, int] = {}
        self.checks = 0
        self.memory_pressure = 1
        self.latest: dict[str, float] = {}
        self._database = database
        # A connection can run one query at a time.
        self._lock = asyncio.Lock()
        self._redis = redis
        self._settings = settings
        self._read_process_ids = read_process_ids
        self._read_values = read_values
        self._samples: defaultdict[str, defaultdict[str, list[float]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._timeline: list[dict[str, float]] = []
        self._stage = "warm-up"
        self._cpu: dict[int, tuple[float, float]] = {}
        self._containers: dict[str, dict[str, str]] = {}
        self._started_at = time.monotonic()
        self._first_order_at: datetime | None = None

    # Separates the results of the stages.
    def set_stage(self, name: str) -> None:
        """Assign the following samples to another stage.

        Args:
            name: Name of the stage.
        """
        self._stage = name

    # Measures until it is cancelled.
    async def run(self) -> None:
        """Keep the three measurements running."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._repeat(_SAMPLE_SECONDS, self._sample))
            group.create_task(self._repeat(_FILE_SECONDS, self._count_files))
            group.create_task(self._repeat(_CHECK_SECONDS, self.check))
            group.create_task(self._watch_containers())

    # Repeats one measurement.
    async def _repeat(self, seconds: float, measure: Callable[[], Any]) -> None:
        """Call a measurement regularly, forever.

        Args:
            seconds: Pause between two measurements.
            measure: What to do.
        """
        while True:
            try:
                await measure()
            # During failure tests, the servers are down on purpose.
            except (OSError, RedisError, asyncpg.PostgresError, asyncpg.InterfaceError):
                pass
            await asyncio.sleep(seconds)

    # Checks correctness while everything is moving.
    async def check(self) -> None:
        """Look for broken guarantees and remember all that were ever seen."""
        async with self._lock:
            if self._first_order_at is None:
                self._first_order_at = await self._database.fetchval("SELECT now()")
            found = await find_violations(self._database, self._first_order_at)
        self.checks += 1
        for name, number in found.items():
            self.violations[name] = max(self.violations.get(name, 0), number)

    # Stores one number.
    def _add(self, name: str, value: float | None) -> None:
        """Add a value to the current stage.

        Args:
            name: What was measured.
            value: The value. None is left out.
        """
        if value is not None:
            self._samples[self._stage][name].append(value)
            self.latest[name] = value

    # Takes one sample of everything that is cheap.
    async def _sample(self) -> None:
        """Measure processes, connections, queues and memory pressure."""
        await self._sample_processes()
        level = await _read_command(
            "sysctl", "-n", "kern.memorystatus_vm_pressure_level"
        )
        self.memory_pressure = max(self.memory_pressure, int(level or 1))
        self._add("memory pressure level", int(level or 1))
        for name, value in self._read_values().items():
            self._add(name, value)

        async with self._lock:
            rows = await self._database.fetch("""
                SELECT coalesce(state, 'none') AS state,
                  coalesce(wait_event_type, '') = 'Lock' AS is_blocked, count(*)
                FROM pg_stat_activity
                WHERE datname = current_database() AND pid <> pg_backend_pid()
                GROUP BY 1, 2""")
            backlog = await read_backlog(self._database, self._redis, self._settings)
        self._add("PostgreSQL connections", sum(row["count"] for row in rows))
        self._add(
            "PostgreSQL connections, working",
            sum(row["count"] for row in rows if row["state"] == "active"),
        )
        self._add(
            "PostgreSQL connections, waiting for a lock",
            sum(row["count"] for row in rows if row["is_blocked"]),
        )
        for name, value in backlog.items():
            self._add(f"backlog: {name}", value)
        info = await self._redis.info()
        self._add("Redis clients", info["connected_clients"])
        self._add("Redis data MiB", info["used_memory"] / 2**20)
        self._add("Redis commands per second", info["instantaneous_ops_per_sec"])
        self._timeline.append(
            {
                "second": round(time.monotonic() - self._started_at),
                "unfinished_jobs": backlog["unfinished_jobs"] or 0,
                "due_jobs": backlog["due_jobs"] or 0,
                "outbox_events": backlog["outbox_events"] or 0,
                "open_streams": self.latest.get("open streams", 0),
            }
        )

    # Measures our own programs.
    async def _sample_processes(self) -> None:
        """Read CPU time and memory of the programs and of the harness."""
        ids = dict(self._read_process_ids()) | {"load generator": os.getpid()}
        output = await _read_command("ps", "-axo", "pid=,ppid=,time=,rss=")
        now = time.monotonic()
        rows = [line.split() for line in output.splitlines()]
        table = {int(row[0]): row[1:] for row in rows if len(row) == 4}
        for name, main_id in ids.items():
            # Uvicorn with several workers has child processes.
            members = [main_id] + [
                pid for pid, row in table.items() if int(row[0]) == main_id
            ]
            if name == "load generator":
                members = [main_id]
            cpu, memory, is_complete = 0.0, 0.0, True
            for pid in members:
                if pid not in table:
                    continue
                _, cpu_text, rss = table[pid]
                used = parse_cpu_time(cpu_text)
                before = self._cpu.get(pid)
                self._cpu[pid] = (now, used)
                memory += int(rss) / 1024
                if before is None:
                    is_complete = False
                else:
                    cpu += (used - before[1]) / (now - before[0]) * 100
            if is_complete:
                self._add(f"CPU % {name}", cpu)
            self._add(f"memory MiB {name}", memory)
        for service, values in self._containers.items():
            self._add(f"CPU % {service}", float(values["CPUPerc"].rstrip("%")))
            number, unit = re.match(r"([\d.]+)(\w+)", values["MemUsage"]).groups()  # type: ignore[union-attr]
            self._add(f"memory MiB {service}", float(number) * _UNITS[unit])

    # Counts open files and sockets.
    async def _count_files(self) -> None:
        """Count the file descriptors of our programs. Each connection is one."""
        for name, pid in dict(self._read_process_ids()).items():
            output = await _read_command("lsof", "-p", str(pid))
            if output:
                self._add(f"open files {name}", len(output.splitlines()) - 1)

    # Reads the numbers of Docker.
    async def _watch_containers(self) -> None:
        """Follow ``docker stats``, which prints about one line per second."""
        process = await asyncio.create_subprocess_exec(
            "docker",
            "stats",
            "--format",
            "{{json .}}",
            f"{PROJECT}-postgres-1",
            f"{PROJECT}-redis-1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert process.stdout is not None
        try:
            async for line in process.stdout:
                # Docker clears the screen with control characters before the JSON.
                start = line.find(b"{")
                if start < 0:
                    continue
                values = json.loads(line[start : line.rfind(b"}") + 1])
                if values["MemUsage"].startswith("--"):
                    continue
                service = "Redis" if "redis" in values["Name"] else "PostgreSQL"
                self._containers[service] = values
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()

    # Prepares a stage for the report.
    def summary(self, stage: str) -> dict[str, dict[str, float]]:
        """Return average and largest value of everything measured in a stage.

        Args:
            stage: Name of the stage.
        """
        return {
            name: {
                "mean": round(statistics.fmean(values), 1),
                "max": round(max(values), 1),
                "last": round(values[-1], 1),
            }
            for name, values in sorted(self._samples[stage].items())
        }

    # Shows how the queues developed.
    @property
    def timeline(self) -> list[dict[str, float]]:
        """Return the queue lengths of all samples."""
        return self._timeline
