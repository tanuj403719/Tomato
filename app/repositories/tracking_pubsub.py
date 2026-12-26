"""Notifications about changes, sent through Redis Pub/Sub.

There is one channel per order and one per rider:

- ``<prefix>:tracking:order:<order ID>``
- ``<prefix>:tracking:rider:<rider ID>``

Pub/Sub works like a radio: everyone who listens at this moment hears the message,
and nobody can hear it later. The messages therefore contain no state. They only
say "look again", and the current state is read from PostgreSQL and Redis.
"""

import time
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

# How often a silent connection is tested.
_PING_SECONDS = 5


# Names the channel of an order.
def order_channel(key_prefix: str, order_id: uuid.UUID) -> str:
    """Return the channel on which changes of an order are announced.

    Args:
        key_prefix: Start of every name of this application. Channels are shared by
            all databases of a Redis server, so only the prefix keeps them apart.
        order_id: The order.
    """
    return f"{key_prefix}:tracking:order:{order_id}"


# Names the channel of a rider.
def rider_channel(key_prefix: str, rider_id: uuid.UUID) -> str:
    """Return the channel on which movements of a rider are announced.

    Args:
        key_prefix: Start of every name of this application.
        rider_id: The rider.
    """
    return f"{key_prefix}:tracking:rider:{rider_id}"


# Sends notifications.
class TrackingPublisher:
    """Announces changes of orders.

    Movements of riders are announced by the script that stores them, see
    ``RiderLocationRepository``.
    """

    # Stores the client.
    def __init__(self, redis: Redis, key_prefix: str) -> None:
        """Create the publisher.

        Args:
            redis: The shared client of this process.
            key_prefix: Start of every name of this application.
        """
        self._redis = redis
        self._key_prefix = key_prefix

    # Announces one change.
    async def publish_order_change(self, order_id: uuid.UUID) -> None:
        """Tell everyone who follows an order to look again.

        Args:
            order_id: Order that was changed. The change must be committed.
        """
        await self._redis.publish(
            order_channel(self._key_prefix, order_id),
            # For people who watch the channel. Our own listener needs no content.
            datetime.now(UTC).isoformat(),
        )


# Describes something that arrived.
@dataclass(frozen=True)
class Notification:
    """A reason to look at a channel's orders again.

    Attributes:
        channel: Name of the channel.
        is_confirmation: True if Redis has just confirmed the subscription. From
            now on, nothing is missed. Before, something may have been.
    """

    channel: str
    is_confirmation: bool


# Listens to many channels through a single connection.
class TrackingSubscription:
    """One Pub/Sub connection. Only one task may use it.

    A connection that listens cannot run ordinary commands, so this one is taken
    out of the pool until ``close``.
    """

    # Prepares the connection.
    def __init__(self, redis: Redis) -> None:
        """Create the subscription without connecting.

        Args:
            redis: The shared client of this process.
        """
        self._pubsub = redis.pubsub()
        self._channels: set[str] = set()
        self._last_received = self._last_ping = time.monotonic()

    # Changes what we listen to.
    async def listen_to(self, channels: Collection[str]) -> None:
        """Subscribe to new channels and leave those that are not listed.

        Args:
            channels: All channels that are needed now. Must not be empty before
                the first call of ``receive``.
        """
        wanted = set(channels)
        if new := wanted - self._channels:
            await self._pubsub.subscribe(*new)
        if old := self._channels - wanted:
            await self._pubsub.unsubscribe(*old)
        self._channels = wanted

    # Waits for the next notification.
    async def receive(self, timeout_seconds: float) -> Notification | None:
        """Return what arrives within a short time.

        Args:
            timeout_seconds: Longest time to wait.

        Returns:
            The notification, or None if nothing important arrived.

        Raises:
            redis.exceptions.RedisError: If the connection is broken, also if it
                looks intact but Redis does not answer any more.
        """
        await self._check_connection()
        message = await self._pubsub.get_message(timeout=timeout_seconds)
        if message is None:
            return None
        self._last_received = time.monotonic()
        if message["type"] not in ("subscribe", "message"):
            return None
        return Notification(message["channel"], message["type"] == "subscribe")

    # Finds connections that died silently.
    async def _check_connection(self) -> None:
        """Send ``PING`` from time to time and expect a reaction to the last one.

        If a network cable is cut, nobody tells us. Silence would look the same
        as "nothing has changed".
        """
        now = time.monotonic()
        if now - self._last_ping < _PING_SECONDS:
            return
        if self._last_received < self._last_ping:
            raise RedisConnectionError("No answer to PING")
        self._last_ping = now
        await self._pubsub.ping()

    # Gives the connection back.
    async def close(self) -> None:
        """End all subscriptions."""
        await self._pubsub.aclose()
