"""Rider positions and their age, stored in Redis.

Two sorted sets are always changed together:

- ``<prefix>:riders:geo``: rider ID -> position, as a geohash
- ``<prefix>:riders:last_seen``: rider ID -> time of the last update, in ms

Every demonstration has its own pair, ``<prefix>:demo-riders:<session ID>:geo`` and
``...:last_seen``. A search looks only into one pair. If all riders shared one index,
the nearest candidates could all belong to other demonstrations, and the few suitable
riders behind them would never be examined.

All times come from the clock of the Redis server, so application servers with
slightly different clocks cannot disagree about who is online.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

from app.repositories.tracking_pubsub import rider_channel

# A Lua script runs inside Redis without interruption: no other command can
# happen between its steps. It must stay short, because everyone else waits.

# KEYS: geo, last_seen. ARGV: rider ID, longitude, latitude, "1" to add a rider
# who is not stored yet, channel for the notification, seconds until both keys vanish
# or "0" for never. Returns the time in ms, or nil if nothing was stored.
#
# The notification is part of the script, so it costs no further round trip. Redis
# does not undo earlier steps if a later one fails. That is why the notification
# comes last, and pcall ignores its errors: the position is stored in any case.
_SAVE_SCRIPT = """
if ARGV[4] ~= '1' and not redis.call('ZSCORE', KEYS[2], ARGV[1]) then
    return nil
end
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
redis.call('GEOADD', KEYS[1], ARGV[2], ARGV[3], ARGV[1])
redis.call('ZADD', KEYS[2], now, ARGV[1])
if ARGV[6] ~= '0' then
    redis.call('EXPIRE', KEYS[1], ARGV[6])
    redis.call('EXPIRE', KEYS[2], ARGV[6])
end
redis.pcall('PUBLISH', ARGV[5], now)
return now
"""

# KEYS: geo, last_seen. ARGV: timeout in ms, largest number to remove. Returns
# the number of removed riders. "(" leaves out riders exactly at the limit.
_REMOVE_STALE_SCRIPT = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local stale = redis.call(
    'ZRANGE', KEYS[2], '-inf', '(' .. (now - ARGV[1]), 'BYSCORE', 'LIMIT', 0, ARGV[2]
)
if #stale > 0 then
    redis.call('ZREM', KEYS[1], unpack(stale))
    redis.call('ZREM', KEYS[2], unpack(stale))
end
return #stale
"""

# Redis deletes the positions of a demonstration by itself, this long after its last
# update. So no list of demonstrations is needed to clean up, and nothing can be left
# behind, however a demonstration ends. Much longer than the time after which a rider is
# offline, so the last known position can still be shown.
_DEMO_KEYS_LIFETIME_SECONDS = 3600


# Describes what Redis knows about one rider.
@dataclass(frozen=True)
class RiderPosition:
    """A rider's latest position.

    Attributes:
        latitude: Degrees north.
        longitude: Degrees east.
        last_seen_at: When the position was stored.
        is_online: Whether that was recent enough.
        online_for_seconds: How long the rider stays online without another
            update. Negative if they are offline already.
    """

    latitude: float
    longitude: float
    last_seen_at: datetime
    is_online: bool
    online_for_seconds: float


# Describes a rider found by a search.
@dataclass(frozen=True)
class FoundRider:
    """An online rider near a point.

    Attributes:
        rider_id: The rider.
        distance_km: Straight-line distance from the point.
        latitude: Degrees north.
        longitude: Degrees east.
    """

    rider_id: uuid.UUID
    distance_km: float
    latitude: float
    longitude: float


# Turns a time reported by Redis into a single number.
def _to_milliseconds(redis_time: tuple[int, int]) -> int:
    """Convert the answer of the ``TIME`` command.

    Args:
        redis_time: Seconds, and microseconds within the current second.

    Returns:
        Unix time in milliseconds.
    """
    seconds, microseconds = redis_time
    return seconds * 1000 + microseconds // 1000


# Reads and writes rider positions.
class RiderLocationRepository:
    """Redis operations on the positions of one scope.

    The scope is either all ordinary riders, or the riders of one demonstration. An
    object can only reach the keys of its own scope, so no method can mix them up.
    """

    # Stores the client and prepares the keys and scripts.
    def __init__(
        self,
        redis: Redis,
        key_prefix: str,
        inactivity_timeout_seconds: int,
        demo_session_id: uuid.UUID | None = None,
    ) -> None:
        """Create the repository.

        Args:
            redis: The application's shared client.
            key_prefix: Start of every key name.
            inactivity_timeout_seconds: Age after which a position is stale.
            demo_session_id: Demonstration whose riders are meant, or None for the
                ordinary ones.
        """
        self._redis = redis
        self._key_prefix = key_prefix
        self._demo_session_id = demo_session_id
        riders = (
            f"{key_prefix}:riders"
            if demo_session_id is None
            else f"{key_prefix}:demo-riders:{demo_session_id}"
        )
        self._geo_key = f"{riders}:geo"
        self._last_seen_key = f"{riders}:last_seen"
        self._timeout_seconds = inactivity_timeout_seconds
        self._timeout_ms = inactivity_timeout_seconds * 1000
        self._keys_lifetime_seconds = (
            0 if demo_session_id is None else _DEMO_KEYS_LIFETIME_SECONDS
        )
        # Nothing is sent here. Calling a script sends only its hash, and the
        # full text just once, if Redis does not know it yet.
        self._save_script = redis.register_script(_SAVE_SCRIPT)
        self._remove_stale_script = redis.register_script(_REMOVE_STALE_SCRIPT)

    # Switches to the riders who belong together.
    def for_scope(self, demo_session_id: uuid.UUID | None) -> "RiderLocationRepository":
        """Return a repository that sees only the riders of one scope.

        Args:
            demo_session_id: Demonstration, or None for ordinary riders. It must come
                from a verified token or from PostgreSQL.

        Returns:
            This object if it has the right scope already, otherwise a new one that
            shares the same client.
        """
        if demo_session_id == self._demo_session_id:
            return self
        return RiderLocationRepository(
            self._redis, self._key_prefix, self._timeout_seconds, demo_session_id
        )

    # Forgets a whole demonstration.
    async def remove_all(self) -> None:
        """Delete every position of a demonstration that is over.

        Raises:
            ValueError: If this is the scope of the ordinary riders. Nobody may ever
                delete all of them at once.
        """
        if self._demo_session_id is None:
            raise ValueError("Only the riders of a demonstration can be removed")
        await self._redis.delete(self._geo_key, self._last_seen_key)

    # Stores where a rider is and that they are online.
    async def save(
        self,
        rider_id: uuid.UUID,
        latitude: float,
        longitude: float,
        *,
        add_unknown: bool,
    ) -> datetime | None:
        """Replace a rider's position and update time in one atomic step.

        Customers who follow this rider are notified by the same step.

        Args:
            rider_id: Rider who moved.
            latitude: Degrees north, within the limits of Redis.
            longitude: Degrees east.
            add_unknown: Whether to add a rider who is not stored yet. Pass
                True only after confirming that the rider exists.

        Returns:
            The recorded time, or None if the rider is not stored yet and
            ``add_unknown`` is False. Nothing was changed in that case.
        """
        saved_at = await self._save_script(
            keys=[self._geo_key, self._last_seen_key],
            args=[
                str(rider_id),
                longitude,
                latitude,
                int(add_unknown),
                rider_channel(self._key_prefix, rider_id),
                self._keys_lifetime_seconds,
            ],
        )
        if saved_at is None:
            return None
        return datetime.fromtimestamp(saved_at / 1000, UTC)

    # Reads what is stored about one rider.
    async def find(self, rider_id: uuid.UUID) -> RiderPosition | None:
        """Look up a rider's latest position, even if it is stale.

        Args:
            rider_id: Rider to look up.

        Returns:
            The position, or None if none is stored.
        """
        return (await self.find_many([rider_id])).get(rider_id)

    # Reads what is stored about several riders.
    async def find_many(
        self, rider_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, RiderPosition]:
        """Look up the latest positions of riders with a single round trip.

        Args:
            rider_ids: Riders to look up. Must not be empty.

        Returns:
            The positions, also stale ones. Riders without one are left out.
        """
        members = [str(rider_id) for rider_id in rider_ids]
        # transaction=True wraps the commands in MULTI and EXEC, so each
        # position and its time belong to the same update.
        async with self._redis.pipeline(transaction=True) as pipeline:
            pipeline.geopos(self._geo_key, *members)
            pipeline.zmscore(self._last_seen_key, members)
            pipeline.time()
            coordinates, last_seen, now = await pipeline.execute()
        now_ms = _to_milliseconds(now)
        return {
            rider_id: RiderPosition(
                # Redis stores the longitude first.
                latitude=place[1],
                longitude=place[0],
                last_seen_at=datetime.fromtimestamp(seen / 1000, UTC),
                is_online=self._is_fresh(seen, now_ms),
                online_for_seconds=(seen + self._timeout_ms - now_ms) / 1000,
            )
            for rider_id, place, seen in zip(
                rider_ids, coordinates, last_seen, strict=True
            )
            if place is not None and seen is not None
        }

    # Finds online riders around a point.
    async def search(
        self, latitude: float, longitude: float, radius_km: float, count: int
    ) -> tuple[list[FoundRider], bool]:
        """Return the online riders among the nearest stored ones.

        Args:
            latitude: Degrees north, within the limits of Redis.
            longitude: Degrees east.
            radius_km: Largest straight-line distance.
            count: How many stored riders to examine, nearest first.

        Returns:
            The online riders by distance, and whether more riders than
            ``count`` may be stored within the radius.
        """
        found = await self._redis.geosearch(
            self._geo_key,
            longitude=longitude,
            latitude=latitude,
            radius=radius_km,
            unit="km",
            sort="ASC",
            count=count,
            withdist=True,
            withcoord=True,
        )
        if not found:
            return [], False

        # Both commands travel together. They need not be atomic with the
        # search: a result is only a suggestion and may be old a moment later.
        async with self._redis.pipeline(transaction=False) as pipeline:
            pipeline.zmscore(self._last_seen_key, [member for member, _, _ in found])
            pipeline.time()
            last_seen, redis_time = await pipeline.execute()
        now = _to_milliseconds(redis_time)

        online = [
            FoundRider(
                rider_id=uuid.UUID(member),
                distance_km=distance,
                latitude=found_latitude,
                longitude=found_longitude,
            )
            for (member, distance, (found_longitude, found_latitude)), seen in zip(
                found, last_seen, strict=True
            )
            if seen is not None and self._is_fresh(seen, now)
        ]
        return online, len(found) == count

    # Deletes riders who stopped sending updates.
    async def remove_stale(
        self, batch_size: int, age_seconds: int | None = None
    ) -> int:
        """Remove up to one batch of stale riders in one atomic step.

        Redis checks the age and deletes without interruption. An update that
        arrives at the same moment is either stored before the check, so the
        rider is fresh, or after the deletion, so the rider is added again.

        Args:
            batch_size: Most riders to remove, at most a few thousand.
            age_seconds: Remove only riders who were silent for longer than this.
                By default, all who are offline.

        Returns:
            How many riders were removed.
        """
        age_ms = self._timeout_ms if age_seconds is None else age_seconds * 1000
        return await self._remove_stale_script(
            keys=[self._geo_key, self._last_seen_key],
            args=[age_ms, batch_size],
        )

    # Decides whether an update is recent.
    def _is_fresh(self, last_seen_ms: float, now_ms: int) -> bool:
        """Compare the age of an update with the timeout.

        Args:
            last_seen_ms: When the update was stored.
            now_ms: Current time of the Redis server.

        Returns:
            True if the update is not older than the timeout.
        """
        return now_ms - last_seen_ms <= self._timeout_ms
