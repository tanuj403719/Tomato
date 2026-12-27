"""Regular repairs and cleanup, done by the dispatch worker beside its main work.

Both jobs only repair what is left over. Nothing in the normal path waits for them.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import timedelta

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.exceptions.dispatch import RedisUnavailableError
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.redis_streams import DispatchConsumerRepository
from app.schemas.dispatch import DispatchMessage
from app.services.dispatch_consumer import JOB_CREATED, start_dispatch
from app.services.rider_locations import RiderLocationService
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Finds orders that were forgotten between the publisher and the dispatch worker.
class DispatchReconciler:
    """Starts the search for READY orders whose message was lost.

    The publisher notes that Redis has an event. If Redis loses the message after
    that, for example because its disk is damaged, nobody would ever look for a rider.
    PostgreSQL still knows everything: the order, its event, and that no job exists.

    The job is created directly instead of sending the message again. If the worker is
    only slow, more messages would make it even slower. A job, on the other hand, turns
    the late message into a harmless repetition.
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        notifier: TrackingNotifier,
        on_job_created: Callable[[], None],
        settings: Settings,
        worker_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            notifier: Tells customers who are watching about the search.
            on_job_created: Wakes the scheduler of this worker.
            settings: Settings with the ``dispatch_reconcile_...`` values.
            worker_id: Name of this worker in the logs.
        """
        self._session_factory = session_factory
        self._notifier = notifier
        self._on_job_created = on_job_created
        self._worker_id = worker_id
        self._timeout = settings.dispatch_operation_timeout_seconds
        self._grace = timedelta(seconds=settings.dispatch_reconcile_grace_seconds)
        self._limit = settings.dispatch_reconcile_batch_size
        # Orders that were reported already, so the log is not filled with them.
        self._reported: set[uuid.UUID] = set()

    # Repairs one batch.
    async def reconcile(self, stop: asyncio.Event) -> bool:
        """Create the missing jobs, and report orders that cannot be repaired.

        Several workers may do this at the same time. The lock on the order lets one
        of them create the job, and the others see that it exists.

        Args:
            stop: Set when the worker should end. The current order is finished.

        Returns:
            True if there may be more to repair at once.

        Raises:
            Exception: Any outage of PostgreSQL. The next round starts again.
        """
        async with asyncio.timeout(self._timeout), self._session_factory() as session:
            jobs = DispatchJobRepository(session)
            messages = await jobs.find_lost_messages(self._grace, self._limit)
            broken = await jobs.find_orders_without_event(self._grace, self._limit)
        self._report(broken)

        for message in messages:
            if stop.is_set():
                return False
            await self._repair(message)
        return len(messages) == self._limit

    # Repairs one order.
    async def _repair(self, message: DispatchMessage) -> None:
        """Handle the event of an order as if its message had arrived.

        Args:
            message: What the lost message said, taken from PostgreSQL.
        """
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            outcome = await start_dispatch(session, message)
        details = {
            "worker": self._worker_id,
            "event_id": str(message.event_id),
            "order_id": str(message.order_id),
        }
        if outcome != JOB_CREATED:
            # The message or another worker was faster after all.
            logger.info("Nothing to repair", extra=details | {"reason": outcome})
            return
        logger.warning("Lost dispatch message repaired", extra=details)
        self._on_job_created()
        await self._notifier.order_changed(message.order_id)

    # Tells a person about orders that need one.
    def _report(self, order_ids: Sequence[uuid.UUID]) -> None:
        """Log orders whose event is missing or was rejected, each only once.

        No event is invented for them. We only ever create events together with READY,
        so a missing one means that something unknown has happened.

        Args:
            order_ids: Orders that cannot be repaired.
        """
        for order_id in set(order_ids) - self._reported:
            logger.error(
                "Ready order has no usable event, needs a person",
                extra={"worker": self._worker_id, "order_id": str(order_id)},
            )
        self._reported = set(order_ids)


# Removes from Redis what nobody needs any more.
class RedisCleanup:
    """Keeps the index of positions and the dispatch stream small.

    A rider is offline 60 seconds after the last location. Every search checks that by
    itself, so the result never depends on this cleanup. The position itself stays for
    a while longer, because a customer who follows the rider still sees where they were
    last.

    Finished messages stay in the stream until they are removed here. Nobody needs them:
    PostgreSQL knows everything they said. But the newest ones are useful when somebody
    looks for a mistake.
    """

    # Stores what is needed.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        create_locations: Callable[[AsyncSession], RiderLocationService],
        stream: DispatchConsumerRepository,
        settings: Settings,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates the session that the location service expects.
                The cleanup runs no query, so no connection is used.
            create_locations: Builds the service that knows the positions.
            stream: The dispatch stream.
            settings: Settings with the ``rider_cleanup_...`` values and the length of
                the stream.
        """
        self._session_factory = session_factory
        self._create_locations = create_locations
        self._stream = stream
        self._timeout = settings.dispatch_operation_timeout_seconds
        self._age_seconds = settings.rider_cleanup_after_seconds
        self._stream_max_length = settings.dispatch_stream_max_length

    # Removes both.
    async def clean_up(self, stop: asyncio.Event) -> bool:
        """Remove riders who have been silent for too long, and old finished messages.

        Args:
            stop: Not needed: each step ends after the time limit of one operation.

        Returns:
            False. The next round follows after the usual pause.

        Raises:
            RedisUnavailableError: If Redis failed or took too long.
        """
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._session_factory() as session,
            ):
                await self._create_locations(session).remove_stale_riders(
                    self._age_seconds
                )
            async with asyncio.timeout(self._timeout):
                removed = await self._stream.trim(self._stream_max_length)
        # TimeoutError is a kind of OSError.
        except (RedisError, OSError) as error:
            raise RedisUnavailableError(type(error).__name__) from error
        if removed:
            logger.info("Finished messages removed", extra={"messages": removed})
        return False
