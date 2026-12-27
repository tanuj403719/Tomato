"""Rules for turning stream messages into durable dispatch jobs."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.postgres import is_postgres_outage
from app.exceptions.dispatch import InvalidMessageError, RedisUnavailableError
from app.models import Order
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.models.outbox_event import ORDER_READY_FOR_DISPATCH
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.orders import OrderRepository
from app.repositories.redis_streams import DispatchConsumerRepository, StreamEntry
from app.schemas.dispatch import SCHEMA_VERSION, DispatchMessage
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)

# Result of ``start_dispatch`` that means new work for the scheduler.
JOB_CREATED = "Dispatch job created"


# Checks the format of a message.
def parse_message(fields: Mapping[str, str]) -> DispatchMessage:
    """Turn the fields of a stream entry into a message.

    Only the format is checked here. Whether the content is true is decided by
    PostgreSQL.

    Args:
        fields: Fields as stored in Redis.

    Returns:
        The message.

    Raises:
        InvalidMessageError: If the message cannot be understood.
    """
    # First, because other fields may differ in another version.
    if fields.get("schema_version") != str(SCHEMA_VERSION):
        raise InvalidMessageError("Unsupported schema version")
    try:
        message = DispatchMessage.model_validate(fields)
    except ValidationError as error:
        # Only the names of the fields, because the values may be anything.
        names = sorted({str(item["loc"][0]) for item in error.errors()})
        raise InvalidMessageError(f"Invalid fields: {', '.join(names)}") from None
    if message.event_type != ORDER_READY_FOR_DISPATCH:
        raise InvalidMessageError("Unknown event type")
    return message


# Reads an event ID for the record of a rejected message.
def read_event_id(fields: Mapping[str, str]) -> uuid.UUID | None:
    """Return the event ID of a message that may be broken.

    Args:
        fields: Fields as stored in Redis.

    Returns:
        The ID, or None if it is missing or not a UUID.
    """
    try:
        return uuid.UUID(fields.get("event_id", ""))
    except ValueError:
        return None


# Decides whether the search for a rider may begin.
def can_start_dispatch(order: Order) -> bool:
    """Check the state of a locked order.

    Args:
        order: Order named by a message.

    Returns:
        True if the order is ready and paid, and nobody has started yet.
    """
    return (
        order.current_status is OrderStatus.READY
        and order.payment_status is PaymentStatus.SUCCEEDED
        and order.dispatch_status is DispatchStatus.NOT_STARTED
        and order.rider_id is None
    )


# Starts the search for a rider, but only once.
async def start_dispatch(session: AsyncSession, message: DispatchMessage) -> str:
    """Create the dispatch job of an order if it is needed.

    Both the consumer and the reconciler use this. The locked order makes them wait
    for each other. The unique constraints of the job would stop a second one even
    if this code had a mistake.

    Args:
        session: Session with a transaction that the caller commits.
        message: Message with a valid format.

    Returns:
        What happened, for the log. ``JOB_CREATED`` if there is a new job.

    Raises:
        InvalidMessageError: If PostgreSQL contradicts the message.
    """
    jobs = DispatchJobRepository(session)
    order = await OrderRepository(session).lock_order(message.order_id)
    event_order_id = await jobs.find_event_order(message.event_id)
    if order is None or event_order_id != order.id:
        raise InvalidMessageError("Event and order do not belong together")
    if order.restaurant_id != message.restaurant_id:
        raise InvalidMessageError("Order belongs to another restaurant")

    # Before looking at the state: a repeated message must change nothing,
    # wherever the search is by now.
    if await jobs.job_exists(order.id):
        return "Duplicate event recognized"
    if can_start_dispatch(order):
        if not await DemoScopeRepository(session).lock_if_active(order.demo_session_id):
            # The demonstration ended before its message arrived. FAILED also tells the
            # reconciler that this order is not forgotten. See ``end_demo_dispatch``.
            order.dispatch_status = DispatchStatus.FAILED
            return "Demo session has ended"
        await jobs.add_job(order.id, message.event_id)
        order.dispatch_status = DispatchStatus.SEARCHING
        return JOB_CREATED
    # We create events only together with READY, so an earlier status means that
    # something is wrong.
    if order.current_status in (OrderStatus.PLACED, OrderStatus.ACCEPTED):
        raise InvalidMessageError("Order is not ready")
    return "Dispatch not needed"


# Takes messages from Redis and makes their work durable.
class DispatchConsumerService:
    """Creates exactly one dispatch job per order, however often a message comes.

    A message is confirmed only after PostgreSQL has saved what follows from it.
    If the worker stops in between, the message is delivered again and recognised
    as a repetition.
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        stream: DispatchConsumerRepository,
        notifier: TrackingNotifier,
        on_job_created: Callable[[], None],
        settings: Settings,
        worker_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            stream: Source of the messages.
            notifier: Tells customers who are watching about the search.
            on_job_created: Wakes the scheduler of this worker.
            settings: Settings with the ``dispatch_...`` values.
            worker_id: Name of this worker in the logs.
        """
        self._session_factory = session_factory
        self._stream = stream
        self._notifier = notifier
        self._on_job_created = on_job_created
        self._settings = settings
        self._worker_id = worker_id
        self._timeout = settings.dispatch_operation_timeout_seconds
        self._is_group_ready = False

    # Handles abandoned messages first, then new ones.
    async def consume(self, stop: asyncio.Event) -> bool:
        """Receive and handle up to one batch of each kind.

        Without new messages, this waits inside Redis for a short time. No
        database connection is used meanwhile.

        Args:
            stop: Set when the worker should end. The current message is
                finished, and the others stay pending for another worker.

        Returns:
            True. The next call can follow at once, because the waiting happens
            here.

        Raises:
            RedisUnavailableError: If Redis cannot be used.
            Exception: Any outage of PostgreSQL. Messages that were not handled
                stay pending.
        """
        if not self._is_group_ready:
            was_created = await self._call_redis(self._stream.ensure_group())
            self._is_group_ready = True
            logger.info(
                "Consumer group ready",
                extra={"worker": self._worker_id, "was_created": was_created},
            )

        count = self._settings.dispatch_stream_read_count
        idle_seconds = self._settings.dispatch_pending_idle_timeout_seconds
        received_at = time.monotonic()
        abandoned = await self._call_redis(
            self._stream.reclaim(count, int(idle_seconds * 1000))
        )
        if abandoned:
            self._log_received("Pending messages recovered", abandoned)
            await self._handle_all(abandoned, received_at, stop)
        if stop.is_set():
            return True

        block_ms = self._settings.dispatch_stream_block_ms
        received_at = time.monotonic()
        new = await self._call_redis(
            self._stream.read_new(count, block_ms), extra_seconds=block_ms / 1000
        )
        if new:
            self._log_received("Messages received", new)
            await self._handle_all(new, received_at, stop)
        return True

    # Handles messages one after another.
    async def _handle_all(
        self, entries: Sequence[StreamEntry], received_at: float, stop: asyncio.Event
    ) -> None:
        """Handle messages until all are done, time is over or we should stop.

        A problem with one message does not affect the others. The message stays
        pending and is tried again after the idle time, not immediately.

        Args:
            entries: Messages that are pending for this worker.
            received_at: Monotonic time before they were received.
            stop: Set when the worker should end.

        Raises:
            Exception: Any outage, because the other messages would fail too.
        """
        # After the idle time, another worker may take the messages over. That
        # would be harmless, but it is wasted work.
        idle_seconds = self._settings.dispatch_pending_idle_timeout_seconds
        latest_start = received_at + idle_seconds - 2 * self._timeout
        for number, entry in enumerate(entries):
            if stop.is_set() or time.monotonic() > latest_start:
                logger.info(
                    "Messages left pending",
                    extra={
                        "worker": self._worker_id,
                        "messages": len(entries) - number,
                    },
                )
                return
            try:
                await self._handle(entry)
            except Exception as error:
                if isinstance(error, RedisUnavailableError) or is_postgres_outage(
                    error
                ):
                    raise
                logger.exception(
                    "Message failed unexpectedly, left pending",
                    extra={"worker": self._worker_id, "entry_id": entry.id},
                )

    # Handles one message from start to end.
    async def _handle(self, entry: StreamEntry) -> None:
        """Save what follows from a message, then confirm it.

        Args:
            entry: Message that is pending for this worker.
        """
        started_at = time.monotonic()
        details: dict[str, object] = {"worker": self._worker_id, "entry_id": entry.id}
        order_id = None
        try:
            message = parse_message(entry.fields)
            details |= {
                "event_id": str(message.event_id),
                "order_id": str(message.order_id),
            }
            async with self._transaction() as session:
                outcome = await start_dispatch(session, message)
        except InvalidMessageError as error:
            async with self._transaction() as session:
                await DispatchJobRepository(session).reject_message(
                    self._stream.key,
                    entry.id,
                    read_event_id(entry.fields),
                    str(error),
                )
            logger.error("Message rejected", extra=details | {"reason": str(error)})
        else:
            logger.info(outcome, extra=details)
            order_id = message.order_id
            # After the commit, or the scheduler would not see the job yet.
            if outcome == JOB_CREATED:
                self._on_job_created()

        # Only now, after the commit. In the other order, a crash between the two
        # steps would lose the order.
        await self._call_redis(self._stream.acknowledge(entry.id))
        duration_ms = round((time.monotonic() - started_at) * 1000, 1)
        logger.info(
            "Message acknowledged", extra=details | {"duration_ms": duration_ms}
        )
        # Harmless for a repeated message: whoever looks finds nothing new.
        if order_id is not None:
            await self._notifier.order_changed(order_id)

    # Opens one short transaction.
    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        """Provide a session whose changes are committed at the end.

        Yields:
            A session with a transaction.

        Raises:
            TimeoutError: If the transaction took too long.
        """
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            yield session

    # Runs one Redis command.
    async def _call_redis[T](
        self, command: Awaitable[T], extra_seconds: float = 0
    ) -> T:
        """Wait for Redis, but not forever.

        Args:
            command: Command that was started.
            extra_seconds: Time during which Redis deliberately does not answer.

        Returns:
            The answer.

        Raises:
            RedisUnavailableError: If Redis failed. The group is checked again
                before the next read, because Redis may have lost it.
        """
        try:
            async with asyncio.timeout(self._timeout + extra_seconds):
                return await command
        # TimeoutError is a kind of OSError.
        except (RedisError, OSError) as error:
            self._is_group_ready = False
            # Only the type: the message may contain the address of the server.
            raise RedisUnavailableError(type(error).__name__) from error

    # Reports what arrived.
    def _log_received(self, message: str, entries: Sequence[StreamEntry]) -> None:
        """Log how many messages were received.

        Args:
            message: Text of the log line.
            entries: Messages that arrived together.
        """
        logger.info(
            message, extra={"worker": self._worker_id, "messages": len(entries)}
        )
