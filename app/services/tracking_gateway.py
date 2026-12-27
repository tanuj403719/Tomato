"""One shared place per API process that watches all tracked orders.

If every stream asked PostgreSQL and Redis itself, a thousand customers would need
a thousand connections. Instead, three tasks work for everyone:

- the listener hears notifications and marks orders as "dirty" (look again)
- the timer marks all orders, in case a notification was lost
- the refresher reads all dirty orders at once and hands out the results

Only the refresher creates states, one round after another. So no client can get
an old state after a newer one.
"""

import asyncio
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.retry import calculate_retry_delay
from app.exceptions.limits import TooManyStreamsError
from app.exceptions.tracking import TrackingUnavailableError
from app.models import Order
from app.models.enums import OrderStatus
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.orders import OrderRepository
from app.repositories.rider_locations import RiderLocationRepository, RiderPosition
from app.repositories.tracking_pubsub import (
    TrackingSubscription,
    order_channel,
    rider_channel,
)
from app.schemas.tracking import StreamClosed, TrackingProblem, TrackingState

logger = logging.getLogger(__name__)

# Pause of the refresher after each round. Meanwhile it collects dirty orders. This
# limits the queries to ten per second, however many riders are moving. After a quiet
# time, a round begins at once.
#
# The pause counts from the end of a round, not from its start: with many streams, a
# round takes long, and the requests of all others need the time between two rounds.
_PAUSE_SECONDS = 0.1
# How long the listener waits before it looks for new channels to subscribe to.
_LISTEN_SECONDS = 0.25
# Pause before the listener connects again; it doubles up to the maximum.
_RETRY_BASE_SECONDS = 0.5
_RETRY_MAX_SECONDS = 10

type TrackingEvent = TrackingState | TrackingProblem | StreamClosed


# Decides whether the customer may see where the rider is.
def find_visible_rider(order: Order) -> uuid.UUID | None:
    """Return the rider whose position belongs to this order right now.

    Args:
        order: Loaded order.

    Returns:
        The assigned rider, or None. After the delivery, the rider's way is no
        longer the customer's business.
    """
    if order.current_status in (OrderStatus.READY, OrderStatus.PICKED_UP):
        return order.rider_id
    return None


# Holds the news for one open stream.
class TrackingClient:
    """A mailbox with room for a single event.

    If the client reads slowly, a newer event replaces the waiting one. Every state
    is complete, so skipping some loses nothing, and the memory per client can
    never grow.
    """

    # Creates an empty mailbox.
    def __init__(self, order_id: uuid.UUID) -> None:
        """Create the client.

        Args:
            order_id: Order this client follows.
        """
        self.order_id = order_id
        self._latest: TrackingEvent | None = None
        self._has_news = asyncio.Event()

    # Leaves an event for the client.
    def put(self, event: TrackingEvent) -> None:
        """Replace the waiting event, unless nothing has changed.

        Args:
            event: The newest event.
        """
        # Nothing may replace the message that the stream ends.
        if event == self._latest or isinstance(self._latest, StreamClosed):
            return
        self._latest = event
        self._has_news.set()

    # Waits for news.
    async def get(self) -> TrackingEvent:
        """Return the newest event as soon as there is one.

        This can be cancelled at any time without losing an event.
        """
        await self._has_news.wait()
        self._has_news.clear()
        assert self._latest is not None
        return self._latest


# Describes an order that somebody follows.
@dataclass
class _TrackedOrder:
    """What the gateway remembers about one order.

    Attributes:
        demo_session_id: Demonstration the order belongs to, or None. It never
            changes, and says where the position of the rider is stored.
        rider_id: Rider whose channel we follow for this order.
        clients: All streams of this order, for example from several browser tabs.
    """

    demo_session_id: uuid.UUID | None = None
    rider_id: uuid.UUID | None = None
    clients: set[TrackingClient] = field(default_factory=set)


# Watches orders on behalf of all streams of this process.
class TrackingGateway:
    """Registry of open streams, together with the tasks that feed them.

    Everything runs in one event loop, and the registry is changed only between
    two ``await``. So it needs no lock.
    """

    # Prepares an empty registry.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        locations: RiderLocationRepository,
        redis: Redis,
        settings: Settings,
    ) -> None:
        """Create the gateway. Nothing runs before ``run``.

        Args:
            session_factory: Creates one session for each short query.
            locations: Rider positions.
            redis: The shared client, used for the subscription.
            settings: Settings with the ``tracking_...`` values.
        """
        self._session_factory = session_factory
        self._locations = locations
        self._redis = redis
        self._settings = settings
        self._timeout = settings.tracking_operation_timeout_seconds

        self._orders: dict[uuid.UUID, _TrackedOrder] = {}
        # Channel -> orders to look at when something arrives there. Several
        # orders can have the same rider.
        self._channels: defaultdict[str, set[uuid.UUID]] = defaultdict(set)
        self._have_channels_changed = False
        self._dirty: set[uuid.UUID] = set()
        self._stream_count = 0
        # Demonstration -> its open streams. Without an entry, there are none.
        self._demo_streams: Counter[uuid.UUID] = Counter()
        self._is_closing = False
        # Wake the tasks up, so that they need not ask again and again.
        self._has_orders = asyncio.Event()
        self._has_dirty = asyncio.Event()

    # Tells how much is going on.
    @property
    def stream_count(self) -> int:
        """Number of streams that are open now."""
        return self._stream_count

    # Runs the shared tasks.
    @asynccontextmanager
    async def run(self) -> AsyncIterator[None]:
        """Keep the tasks running until the block ends.

        Yields:
            None. Streams can be registered inside the block.
        """
        tasks = [
            asyncio.create_task(self._listen(), name="tracking-listener"),
            asyncio.create_task(self._refresh(), name="tracking-refresher"),
            asyncio.create_task(self._mark_regularly(), name="tracking-timer"),
        ]
        try:
            yield
        finally:
            self.end_streams()
            for task in tasks:
                task.cancel()
            # Wait until they have really ended and returned their connections.
            await asyncio.gather(*tasks, return_exceptions=True)

    # Adds a stream.
    def register(self, order: Order) -> TrackingClient:
        """Start to follow an order.

        The first state arrives as soon as the order was read again.

        Args:
            order: Order that the customer may see. It was just loaded.

        Returns:
            The mailbox of the new stream. Pass it to ``unregister`` at the end.

        Raises:
            TrackingUnavailableError: If there are too many streams, or the
                process is about to stop.
            TooManyStreamsError: If the demonstration of the order has too many.
        """
        if self._is_closing:
            raise TrackingUnavailableError
        if self._stream_count >= self._settings.tracking_max_streams:
            logger.warning("Too many tracking streams")
            raise TrackingUnavailableError
        demo_session_id = order.demo_session_id
        if demo_session_id is not None:
            # One visitor must not use up the streams of everybody.
            if self._demo_streams[demo_session_id] >= self._settings.demo_max_streams:
                raise TooManyStreamsError
            self._demo_streams[demo_session_id] += 1

        client = TrackingClient(order.id)
        tracked = self._orders.get(order.id)
        if tracked is None:
            tracked = self._orders[order.id] = _TrackedOrder(demo_session_id)
            self._follow(order_channel(self._prefix, order.id), order.id)
            self._follow_rider(order.id, tracked, find_visible_rider(order))
        tracked.clients.add(client)
        self._stream_count += 1
        self._has_orders.set()
        self._mark([order.id])
        return client

    # Removes a stream.
    def unregister(self, client: TrackingClient) -> None:
        """Forget a stream, and its order if nobody else follows it.

        Calling this twice is harmless.

        Args:
            client: Mailbox returned by ``register``.
        """
        tracked = self._orders.get(client.order_id)
        if tracked is None or client not in tracked.clients:
            return
        tracked.clients.remove(client)
        self._stream_count -= 1
        if tracked.demo_session_id is not None:
            self._demo_streams[tracked.demo_session_id] -= 1
            # Forgets demonstrations without streams, so the list cannot grow forever.
            if not self._demo_streams[tracked.demo_session_id]:
                del self._demo_streams[tracked.demo_session_id]
        if tracked.clients:
            return
        self._follow_rider(client.order_id, tracked, None)
        self._unfollow(order_channel(self._prefix, client.order_id), client.order_id)
        del self._orders[client.order_id]
        self._dirty.discard(client.order_id)
        if not self._orders:
            self._has_orders.clear()

    # Prepares the process for its end.
    def end_streams(self) -> None:
        """Ask all streams to end, and accept no new ones."""
        self._is_closing = True
        for tracked in self._orders.values():
            for client in tracked.clients:
                client.put(StreamClosed(reason="server_shutdown"))

    # Gives the start of all channel names.
    @property
    def _prefix(self) -> str:
        """Start of every name of this application."""
        return self._settings.redis_key_prefix

    # Connects a channel with an order.
    def _follow(self, channel: str, order_id: uuid.UUID) -> None:
        """Look at an order whenever something arrives on a channel.

        Args:
            channel: Name of the channel.
            order_id: Order to look at.
        """
        if channel not in self._channels:
            self._have_channels_changed = True
        self._channels[channel].add(order_id)

    # Separates a channel from an order.
    def _unfollow(self, channel: str, order_id: uuid.UUID) -> None:
        """Undo ``_follow``. The channel is left when no order needs it.

        Args:
            channel: Name of the channel.
            order_id: Order that no longer needs it.
        """
        self._channels[channel].discard(order_id)
        if not self._channels[channel]:
            del self._channels[channel]
            self._have_channels_changed = True

    # Follows the right rider.
    def _follow_rider(
        self,
        order_id: uuid.UUID,
        tracked: _TrackedOrder,
        rider_id: uuid.UUID | None,
    ) -> None:
        """Change whose movements matter for an order.

        Args:
            order_id: The order.
            tracked: Its entry in the registry.
            rider_id: Rider to follow from now on, or None.
        """
        if tracked.rider_id == rider_id:
            return
        if tracked.rider_id is not None:
            self._unfollow(rider_channel(self._prefix, tracked.rider_id), order_id)
        if rider_id is not None:
            self._follow(rider_channel(self._prefix, rider_id), order_id)
        tracked.rider_id = rider_id

    # Notes that orders must be read again.
    def _mark(self, order_ids: Iterable[uuid.UUID]) -> None:
        """Mark orders as dirty. Marking one several times costs nothing.

        Args:
            order_ids: Orders that may have changed.
        """
        self._dirty.update(order_ids)
        if self._dirty:
            self._has_dirty.set()

    # Timer: finds what no notification told us.
    async def _mark_regularly(self) -> None:
        """Mark all orders every few seconds, forever.

        This repairs lost notifications. It is also the only way to notice that a
        rider went offline, because silence sends no notification.
        """
        while True:
            await asyncio.sleep(self._settings.tracking_refresh_interval_seconds)
            self._mark(self._orders)

    # Listener: hears notifications.
    async def _listen(self) -> None:
        """Keep one subscription for all orders, forever.

        Without orders there is no connection. After an error, the listener
        connects again, with growing pauses. Meanwhile the timer still works.
        """
        failures = 0
        while True:
            await self._has_orders.wait()
            subscription = TrackingSubscription(self._redis)
            self._have_channels_changed = True
            try:
                while self._channels:
                    if self._have_channels_changed:
                        self._have_channels_changed = False
                        await subscription.listen_to(self._channels)
                    channel = await subscription.receive(_LISTEN_SECONDS)
                    if channel is None:
                        continue
                    failures = 0
                    self._mark(self._channels.get(channel, ()))
            # Whatever went wrong: without this task, nobody would be told about changes
            # any more. It is logged, and a new connection is tried.
            except Exception as error:  # noqa: BLE001
                failures += 1
                self._log_failure("Tracking listener failed", error)
            finally:
                await subscription.close()
            if failures:
                await asyncio.sleep(
                    calculate_retry_delay(
                        failures, _RETRY_BASE_SECONDS, _RETRY_MAX_SECONDS
                    )
                )

    # Refresher: reads and hands out states.
    async def _refresh(self) -> None:
        """Read dirty orders in rounds, forever.

        If a round fails, its clients are told once. The timer marks the orders
        again, so the next attempt follows after the refresh interval.
        """
        loop = asyncio.get_running_loop()
        next_round = loop.time()
        while True:
            await self._has_dirty.wait()
            await asyncio.sleep(max(next_round - loop.time(), 0))
            self._has_dirty.clear()
            order_ids, self._dirty = self._dirty, set()
            if not order_ids:
                continue
            try:
                await self._refresh_orders(order_ids)
            # Whatever went wrong: this task serves all customers, so it must go on.
            except Exception as error:  # noqa: BLE001
                self._log_failure("Tracking states not loaded", error)
                for order_id in order_ids:
                    self._deliver(order_id, TrackingProblem())
            next_round = loop.time() + _PAUSE_SECONDS

    # Reads and hands out the states of some orders.
    async def _refresh_orders(self, order_ids: set[uuid.UUID]) -> None:
        """Read positions first, then the orders, each with one round trip.

        PostgreSQL and Redis cannot be read at the same instant. This sequence
        makes the difference harmless: when an order turns out to be on its way,
        its rider's position is older than that. A position from after the delivery
        can therefore never be shown.

        Args:
            order_ids: Orders to read.
        """
        riders = {}
        scopes: defaultdict[uuid.UUID | None, set[uuid.UUID]] = defaultdict(set)
        for order_id in order_ids:
            if (tracked := self._orders.get(order_id)) is not None:
                riders[order_id] = tracked.rider_id
                if tracked.rider_id is not None:
                    scopes[tracked.demo_session_id].add(tracked.rider_id)
        positions = await self._find_positions(scopes)
        # The connection goes back to the pool at the end of this block. While the
        # streams wait, they use none.
        async with asyncio.timeout(self._timeout), self._session_factory() as session:
            orders = await OrderRepository(session).find_orders(list(riders))
            demos = {order.demo_session_id for order in orders} - {None}
            running = (
                await DemoScopeRepository(session).find_active(demos)
                if demos
                else frozenset()
            )

        for order in orders:
            if order.demo_session_id is not None and (
                order.demo_session_id not in running
            ):
                # The token stopped being valid together with the demonstration, so
                # the stream that was opened with it ends as well.
                self._deliver(order.id, StreamClosed(reason="token_expired"))
                continue
            # The last client may have left while we were reading.
            tracked = self._orders.get(order.id)
            if tracked is None:
                continue
            rider_id = find_visible_rider(order)
            self._follow_rider(order.id, tracked, rider_id)
            if rider_id is not None and rider_id != riders[order.id]:
                # A new rider, whose position we have not read. The next round
                # comes at once and shows both together.
                self._mark([order.id])
                continue
            self._deliver(order.id, self._make_state(order, rider_id, positions))

    # Reads where riders are.
    async def _find_positions(
        self, scopes: Mapping[uuid.UUID | None, set[uuid.UUID]]
    ) -> Mapping[uuid.UUID, RiderPosition] | None:
        """Look up positions, but do not fail without Redis.

        Args:
            scopes: Riders to look up, grouped by demonstration. Ordinary riders have
                the key None. Each group is stored separately and needs a round trip.

        Returns:
            The known positions, or None if Redis cannot be asked. The status of
            the order is still worth showing.
        """
        positions: dict[uuid.UUID, RiderPosition] = {}
        try:
            async with asyncio.timeout(self._timeout):
                for group in await asyncio.gather(
                    *(
                        self._locations.for_scope(scope).find_many(list(rider_ids))
                        for scope, rider_ids in scopes.items()
                    )
                ):
                    positions |= group
            return positions
        except (RedisError, OSError) as error:  # TimeoutError is an OSError.
            self._log_failure("Rider positions not loaded", error)
            return None

    # Combines what was read.
    @staticmethod
    def _make_state(
        order: Order,
        rider_id: uuid.UUID | None,
        positions: Mapping[uuid.UUID, RiderPosition] | None,
    ) -> TrackingState:
        """Build what the customer sees.

        Args:
            order: Loaded order.
            rider_id: Rider the customer may see, or None.
            positions: Known positions, or None if Redis could not be asked.

        Returns:
            The state. Nothing is invented: what is unknown stays None.
        """
        if rider_id is None or positions is None:
            return TrackingState.from_order(order)
        position = positions.get(rider_id)
        is_online = position is not None and position.is_online
        return TrackingState.from_order(order, position, is_online)

    # Hands an event to all streams of an order.
    def _deliver(self, order_id: uuid.UUID, event: TrackingEvent) -> None:
        """Put an event into every mailbox. This never waits for a client.

        Args:
            order_id: Order the event is about.
            event: The event.
        """
        if (tracked := self._orders.get(order_id)) is not None:
            for client in tracked.clients:
                client.put(event)

    # Reports a problem.
    @staticmethod
    def _log_failure(message: str, error: Exception) -> None:
        """Log an error, with details only if it is not an ordinary outage.

        Args:
            message: What failed.
            error: The reason. Its text may contain addresses, so an outage is
                logged by type only.
        """
        is_outage = isinstance(error, (RedisError, OSError, SQLAlchemyError))
        logger.log(
            logging.WARNING if is_outage else logging.ERROR,
            message,
            extra={"error_type": type(error).__name__},
            exc_info=None if is_outage else error,
        )
