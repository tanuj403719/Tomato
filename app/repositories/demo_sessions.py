"""Demo sessions and their limits, stored in Redis.

This only connects a browser with its session. Whether a session is over, and what
belongs to it, is recorded in PostgreSQL. See ``demo_scopes.py``.

- ``<prefix>:demo:session:<hash>``: the actors of one session, as JSON. Redis deletes
  it when the session expires.
- ``<prefix>:demo:active``: hash of every running session -> when it ends, in ms
- ``<prefix>:demo:created``: number of new sessions within the current hour
- ``<prefix>:demo:attempts:<hash>``: attempts to start, for one network address

Only hashes are stored. Whoever reads Redis can therefore not use anybody's session.
"""

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from redis.asyncio import Redis

from app.core.security import hash_text
from app.repositories.attempts import AttemptRepository

_HOUR_SECONDS = 3600

# KEYS: active, created. ARGV: session hash, lifetime in ms, most active sessions, most
# new sessions per window, window in seconds. Returns the result, followed by the end of
# the session in ms, or by the seconds to wait.
#
# Checking and reserving are one step. Otherwise several visitors could all see the last
# free place and all take it.
_RESERVE_SCRIPT = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
    return {'full', 0}
end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[4]) then
    return {'too_many', redis.call('TTL', KEYS[2])}
end
if redis.call('INCR', KEYS[2]) == 1 then
    redis.call('EXPIRE', KEYS[2], ARGV[5])
end
local ends_at = now + ARGV[2]
redis.call('ZADD', KEYS[1], ends_at, ARGV[1])
redis.call('PEXPIREAT', KEYS[1], redis.call('ZRANGE', KEYS[1], -1, -1, 'WITHSCORES')[2])
return {'reserved', ends_at}
"""


# Lists the answers to a request for a new session.
class ReservationResult(StrEnum):
    """Whether there is room for another session."""

    RESERVED = "reserved"
    # Too many sessions are running at the moment.
    FULL = "full"
    # Too many sessions were started within the last hour.
    TOO_MANY = "too_many"


# Describes the actors of one demonstration.
@dataclass(frozen=True)
class DemoSession:
    """A running demo session.

    Attributes:
        id: Name of the session that may be shown. It grants nothing: only the secret
            in the cookie does.
        customer_ids: The customers who order.
        restaurant_ids: The restaurants that prepare the orders.
        rider_ids: The riders who can deliver them.
        expires_at: When the session ends.
    """

    id: uuid.UUID
    customer_ids: list[uuid.UUID]
    restaurant_ids: list[uuid.UUID]
    rider_ids: list[uuid.UUID]
    expires_at: datetime

    # Tells how long the session still lasts.
    def remaining_seconds(self) -> int:
        """Return the full seconds until the session ends, at least zero."""
        return max(0, int((self.expires_at - datetime.now(UTC)).total_seconds()))


# Reads and writes demo sessions.
class DemoSessionRepository:
    """Redis operations on demo sessions."""

    # Stores the client and prepares the keys and scripts.
    def __init__(self, redis: Redis, key_prefix: str) -> None:
        """Create the repository.

        Args:
            redis: Shared Redis client.
            key_prefix: Start of every key name.
        """
        self._redis = redis
        self._prefix = f"{key_prefix}:demo"
        self._active_key = f"{self._prefix}:active"
        self._created_key = f"{self._prefix}:created"
        self._attempts = AttemptRepository(redis, f"{self._prefix}:attempts")
        self._reserve = redis.register_script(_RESERVE_SCRIPT)

    # Counts one attempt to start a session.
    async def count_attempt(self, client: str, window_seconds: int) -> tuple[int, int]:
        """Add one to the attempts of a network address.

        Args:
            client: Address of the caller. Only its hash is stored.
            window_seconds: Time after the first attempt at which counting restarts.

        Returns:
            The number of attempts, and the seconds until counting restarts.
        """
        return await self._attempts.count(client, window_seconds)

    # Takes the attempt of somebody with the right code back.
    async def forgive_attempt(self, client: str) -> None:
        """Do not count the last attempt of a network address.

        Args:
            client: Address of the caller.
        """
        await self._attempts.forgive(client)

    # Takes one of the limited places.
    async def reserve(
        self, secret: str, lifetime_seconds: int, max_active: int, max_per_hour: int
    ) -> tuple[ReservationResult, int]:
        """Reserve a place before anything is created in the database.

        A reservation that is never used ends by itself, like a session.

        Args:
            secret: Secret of the new session.
            lifetime_seconds: How long the session will last.
            max_active: Most sessions at the same time.
            max_per_hour: Most new sessions within an hour.

        Returns:
            The result, and then either the end of the session in ms, or the seconds
            to wait.
        """
        result, number = await self._reserve(
            keys=[self._active_key, self._created_key],
            args=[
                hash_text(secret),
                lifetime_seconds * 1000,
                max_active,
                max_per_hour,
                _HOUR_SECONDS,
            ],
        )
        return ReservationResult(result), number

    # Saves a session whose actors exist.
    async def save(self, secret: str, session: DemoSession) -> None:
        """Store a session until it expires.

        Args:
            secret: Its secret.
            session: What to store.
        """
        # default=str writes the UUIDs and the date as text.
        await self._redis.set(
            self._session_key(secret),
            json.dumps(asdict(session), default=str),
            pxat=int(session.expires_at.timestamp() * 1000),
        )

    # Finds the session that belongs to a cookie.
    async def find(self, secret: str) -> DemoSession | None:
        """Load a session.

        A session that an older version of the application has stored had only one
        customer and one restaurant. The website cannot show it any more, so it ends
        here, and the visitor simply starts a new one.

        Args:
            secret: Value of the cookie, which can be anything.

        Returns:
            The session, or None if it does not exist or has ended.
        """
        text = await self._redis.get(self._session_key(secret))
        if text is None:
            return None
        values: dict[str, Any] = json.loads(text)
        if "customer_ids" not in values:
            await self.remove(secret)
            return None
        return DemoSession(
            id=uuid.UUID(values["id"]),
            customer_ids=[uuid.UUID(actor_id) for actor_id in values["customer_ids"]],
            restaurant_ids=[
                uuid.UUID(actor_id) for actor_id in values["restaurant_ids"]
            ],
            rider_ids=[uuid.UUID(actor_id) for actor_id in values["rider_ids"]],
            expires_at=datetime.fromisoformat(values["expires_at"]),
        )

    # Ends a session or gives a reserved place back.
    async def remove(self, secret: str) -> bool:
        """Delete a session and free its place.

        Args:
            secret: Its secret.

        Returns:
            Whether the session existed.
        """
        # transaction=True: both happen, or neither does.
        async with self._redis.pipeline(transaction=True) as pipeline:
            pipeline.delete(self._session_key(secret))
            pipeline.zrem(self._active_key, hash_text(secret))
            deleted, _ = await pipeline.execute()
        return deleted > 0

    # Names the key of a session.
    def _session_key(self, secret: str) -> str:
        """Return the key under which a session is stored.

        Args:
            secret: Its secret.
        """
        return f"{self._prefix}:session:{hash_text(secret)}"
