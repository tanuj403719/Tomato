"""The Redis Stream that carries orders to the dispatch worker."""

from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.schemas.dispatch import DispatchMessage


# Writes to the dispatch stream.
class DispatchStreamRepository:
    """Appends messages for the dispatch worker."""

    # Stores the client and the name of the stream.
    def __init__(self, redis: Redis, key_prefix: str, stream_name: str) -> None:
        """Create the repository.

        Args:
            redis: Client to use for every message.
            key_prefix: Start of every key of this application.
            stream_name: Rest of the key.
        """
        self._redis = redis
        self._key = f"{key_prefix}:{stream_name}"

    # Appends one message.
    async def add(self, message: DispatchMessage) -> str:
        """Send a message with ``XADD``.

        No maximum length is given, because Redis would then delete old entries
        whether or not someone has read them. ``trim`` removes only finished ones.

        Args:
            message: Message to append.

        Returns:
            The entry ID chosen by Redis, such as ``1766600000000-0``. Getting
            it is the confirmation that Redis stored the entry.

        Raises:
            redis.exceptions.RedisError: If there was no confirmation. After a
                timeout, the entry may exist nevertheless.
        """
        return await self._redis.xadd(self._key, message.to_fields())


# Describes a message as it was received.
@dataclass(frozen=True)
class StreamEntry:
    """One entry of the stream, not validated.

    Attributes:
        id: Entry ID chosen by Redis. It identifies this copy of the message.
        fields: Content, which may be anything.
    """

    id: str
    fields: dict[str, str]


# Reads the dispatch stream as a member of a consumer group.
class DispatchConsumerRepository:
    """Receives messages for one worker.

    Redis gives each message to one member of the group and remembers it as
    pending until that member confirms it.
    """

    # Stores the client and the names Redis needs.
    def __init__(
        self,
        redis: Redis,
        key_prefix: str,
        stream_name: str,
        group: str,
        consumer: str,
    ) -> None:
        """Create the repository.

        Args:
            redis: Client to use for every command.
            key_prefix: Start of every key of this application.
            stream_name: Rest of the key.
            group: Name shared by all workers that divide the messages.
            consumer: Name of this worker. No other worker may use it.
        """
        self._redis = redis
        self.key = f"{key_prefix}:{stream_name}"
        self._group = group
        self._consumer = consumer
        # Where the next search for abandoned messages continues.
        self._reclaim_cursor = "0-0"

    # Makes sure that messages can be read.
    async def ensure_group(self) -> bool:
        """Create the consumer group unless it exists.

        A new group starts at ID 0, so it also receives messages that were
        published before it existed. ``$`` would skip them. The progress of an
        existing group is never changed.

        Returns:
            Whether this call created the group.

        Raises:
            redis.exceptions.RedisError: If the group cannot be used.
        """
        try:
            await self._redis.xgroup_create(
                self.key, self._group, id="0", mkstream=True
            )
        except ResponseError as error:
            # If several workers start at once, one creates the group and the
            # others get this answer. Every other error is a real problem.
            if not str(error).startswith("BUSYGROUP"):
                raise
            return False
        return True

    # Waits for messages that nobody has received yet.
    async def read_new(self, count: int, block_ms: int) -> list[StreamEntry]:
        """Receive messages with ``XREADGROUP``.

        Args:
            count: Most messages to receive.
            block_ms: How long Redis waits if there are none.

        Returns:
            The messages, now pending for this worker. Empty after the wait.
        """
        # ">" means: only messages that were never given to the group.
        answer = await self._redis.xreadgroup(
            self._group, self._consumer, {self.key: ">"}, count=count, block=block_ms
        )
        # One item per stream, and we read only one stream.
        return [
            StreamEntry(entry_id, fields)
            for _, entries in answer or []
            for entry_id, fields in entries
        ]

    # Takes over messages of workers that have stopped.
    async def reclaim(self, count: int, min_idle_ms: int) -> list[StreamEntry]:
        """Receive messages that somebody left unconfirmed, with ``XAUTOCLAIM``.

        Each call looks at a part of the pending messages and remembers where it
        stopped. After the last part, the next call starts from the beginning.

        Args:
            count: Most messages to take over.
            min_idle_ms: Only messages that were given out at least this long
                ago. Younger ones are probably still being handled.

        Returns:
            The messages, now pending for this worker.
        """
        cursor, entries, *_ = await self._redis.xautoclaim(
            self.key,
            self._group,
            self._consumer,
            min_idle_time=min_idle_ms,
            start_id=self._reclaim_cursor,
            count=count,
        )
        # Redis answers "0-0" at the end, which is also the beginning.
        self._reclaim_cursor = cursor
        return [StreamEntry(entry_id, fields) for entry_id, fields in entries]

    # Confirms a message.
    async def acknowledge(self, entry_id: str) -> None:
        """Tell Redis with ``XACK`` that a message is finished.

        It is then no longer pending. The entry itself stays in the stream until
        ``trim`` removes it.

        Args:
            entry_id: Entry that was handled.
        """
        await self._redis.xack(self.key, self._group, entry_id)

    # Keeps the stream from growing forever.
    async def trim(self, keep: int) -> int:
        """Remove the oldest finished messages with ``XTRIM``.

        ``ACKED`` is the important word. Without it, Redis would remove whatever is old,
        also messages that nobody has read during a long outage. With it, Redis removes
        only messages that were delivered to every group and confirmed by it.

        Args:
            keep: How many of the newest messages stay. Redis removes whole blocks of
                about a hundred messages, because that costs almost nothing. So a few
                more may stay.

        Returns:
            How many were removed.
        """
        return await self._redis.xtrim(
            self.key, maxlen=keep, approximate=True, ref_policy="ACKED"
        )


# Describes how far the dispatch workers are.
@dataclass(frozen=True)
class StreamState:
    """Three different numbers that are easily confused.

    Attributes:
        entries: All messages in the stream. Finished ones stay in it, so a large
            number is normal and says nothing about a backlog.
        undelivered: Messages that no worker has received yet, called "lag" in Redis.
            None if Redis cannot tell.
        unconfirmed: Messages that a worker has received but not confirmed. They are
            being handled, or their worker has crashed.
    """

    entries: int
    undelivered: int | None
    unconfirmed: int


# Looks at the stream from outside.
class DispatchStreamMonitor:
    """Reads the state of the dispatch stream. It never receives a message."""

    # Stores the client and the names Redis needs.
    def __init__(
        self, redis: Redis, key_prefix: str, stream_name: str, group: str
    ) -> None:
        """Create the monitor.

        Args:
            redis: Client to use for every command.
            key_prefix: Start of every key of this application.
            stream_name: Rest of the key.
            group: Name of the consumer group of the dispatch workers.
        """
        self._redis = redis
        self._key = f"{key_prefix}:{stream_name}"
        self._group = group

    # Reads the current numbers.
    async def read(self) -> StreamState:
        """Ask Redis for the length of the stream and the progress of the group.

        Redis keeps these numbers ready, so the stream itself is not read.

        Returns:
            The state. If no dispatch worker has ever run, there is no group, and
            every message is undelivered.
        """
        entries = await self._redis.xlen(self._key)
        try:
            groups = await self._redis.xinfo_groups(self._key)
        except ResponseError:
            # Nothing was ever published, so the stream does not exist.
            groups = []
        for group in groups:
            if group["name"] == self._group:
                return StreamState(entries, group["lag"], group["pending"])
        return StreamState(entries, undelivered=entries, unconfirmed=0)
