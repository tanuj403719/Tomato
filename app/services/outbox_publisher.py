"""Rules for moving outbox events from PostgreSQL to Redis."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.retry import calculate_retry_delay
from app.exceptions.outbox import InvalidEventError
from app.models.outbox_event import ORDER_READY_FOR_DISPATCH
from app.repositories.outbox import ClaimedEvent, OutboxRepository
from app.repositories.redis_streams import DispatchStreamRepository
from app.schemas.dispatch import DispatchMessage, ReadyEventPayload

logger = logging.getLogger(__name__)


# Translates an outbox event into the format of the stream.
def build_message(event: ClaimedEvent) -> DispatchMessage:
    """Validate an event and create its message.

    Args:
        event: Event from the database.

    Returns:
        The message to send. It is the same for every attempt.

    Raises:
        InvalidEventError: If the event has an unknown type, lacks a value, or
            names another order in its payload than in its column.
    """
    if event.event_type != ORDER_READY_FOR_DISPATCH:
        raise InvalidEventError("Unknown event type")
    try:
        payload = ReadyEventPayload.model_validate(event.payload)
    except ValidationError as error:
        # Only the names of the fields, because the values may be private.
        fields = sorted({str(part) for item in error.errors() for part in item["loc"]})
        raise InvalidEventError(
            f"Invalid payload: {', '.join(fields) or 'not an object'}"
        ) from None
    if payload.order_id != event.order_id:
        raise InvalidEventError("Payload belongs to another order")
    return DispatchMessage(
        event_id=event.id,
        event_type=event.event_type,
        order_id=payload.order_id,
        restaurant_id=payload.restaurant_id,
        created_at=event.created_at,
    )


# Tells the worker how one pass went.
@dataclass(frozen=True)
class BatchResult:
    """Outcome of one pass over the outbox.

    Attributes:
        claimed: Number of events that were claimed.
        is_redis_available: False if the pass ended early because of Redis.
    """

    claimed: int
    is_redis_available: bool = True


# Publishes events safely while others do the same.
class OutboxPublisherService:
    """Claims events, sends them to Redis and records the result.

    An event is sent at least once, and sometimes twice: if a publisher stops
    after Redis stored the message but before PostgreSQL recorded it, the next
    publisher cannot know that and sends it again.
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        stream: DispatchStreamRepository,
        settings: Settings,
        publisher_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            stream: Destination of the messages.
            settings: Settings with the ``outbox_...`` values.
            publisher_id: Name of this publisher in the logs.
        """
        self._session_factory = session_factory
        self._stream = stream
        self._settings = settings
        self._publisher_id = publisher_id

    # Handles the events that are available now.
    async def publish_batch(self, stop: asyncio.Event) -> BatchResult:
        """Claim one batch of events and try to publish each of them.

        If Redis fails, the other events are given back untried. They would fail
        too, each after its own timeout, and the claims could expire meanwhile.

        Args:
            stop: Set when the worker should end. The current event is finished,
                and the others are given back.

        Returns:
            How many events were claimed and whether Redis worked.

        Raises:
            Exception: Any PostgreSQL error or timeout. Events that were claimed are
                given back if possible. Otherwise they become available when their
                claims expire.
        """
        # A new token each time, so even an earlier claim of this same publisher
        # can be told apart.
        token = uuid.uuid4()
        lease_seconds = self._settings.outbox_claim_lease_seconds
        # Measured from before the claim, so it ends a little early, never late.
        lease_end = time.monotonic() + lease_seconds
        async with self._transaction() as outbox:
            events = await outbox.claim(
                token,
                self._settings.outbox_batch_size,
                timedelta(seconds=lease_seconds),
            )
        if not events:
            return BatchResult(claimed=0)
        self._log_claim(events)

        # One event needs two more steps: sending, and recording the result.
        time_per_event = 2 * self._settings.outbox_operation_timeout_seconds
        is_redis_available = True
        remaining = list(events)
        try:
            while (
                remaining
                and is_redis_available
                and not stop.is_set()
                # Never send an event that someone else may already have taken over.
                and time.monotonic() + time_per_event <= lease_end
            ):
                is_redis_available = await self._publish(remaining[0], token)
                # Only now, so that an event whose result was not recorded is still
                # here.
                remaining.pop(0)
        except Exception:
            await self._try_release(remaining, token)
            raise

        if remaining:
            await self._release(remaining, token)
        return BatchResult(len(events), is_redis_available)

    # Gives back events that are not finished.
    async def _release(self, events: Sequence[ClaimedEvent], token: uuid.UUID) -> None:
        """Make events available again at once, for this publisher or another one.

        Args:
            events: Events that were claimed.
            token: Token they were claimed with.
        """
        async with self._transaction() as outbox:
            await outbox.release([event.id for event in events], token)
        logger.info(
            "Events released",
            extra={"publisher": self._publisher_id, "events": len(events)},
        )

    # Gives events back after PostgreSQL has failed.
    async def _try_release(
        self, events: Sequence[ClaimedEvent], token: uuid.UUID
    ) -> None:
        """Try once to give events back, although PostgreSQL has just failed.

        Often it was only slow for a moment. The events are then sent after one second,
        and not half a minute later, when the claim ends. The first of them may have
        been sent already. It is sent again, which the dispatch worker recognises.

        Events whose result was recorded after all no longer have our token. They are
        never changed.

        Args:
            events: Events that were claimed and not finished.
            token: Token they were claimed with.
        """
        try:
            await self._release(events, token)
        except Exception as error:  # noqa: BLE001 - the first error is the one that counts
            logger.warning(
                "Events not released, waiting for the end of the claim",
                extra={
                    "publisher": self._publisher_id,
                    "events": len(events),
                    "error_type": type(error).__name__,
                },
            )

    # Handles one claimed event from start to end.
    async def _publish(self, event: ClaimedEvent, token: uuid.UUID) -> bool:
        """Send one event and record what happened.

        No transaction is open while Redis is working. A slow Redis therefore
        never keeps rows locked or a database connection busy.

        Args:
            event: Event to send.
            token: Token it was claimed with.

        Returns:
            False if Redis did not confirm the message.
        """
        details = {
            "publisher": self._publisher_id,
            "event_id": str(event.id),
            "order_id": str(event.order_id),
            "attempt": event.attempt_count + 1,
        }
        try:
            message = build_message(event)
        except InvalidEventError as error:
            async with self._transaction() as outbox:
                is_owner = await outbox.reject(event.id, token, str(error))
            logger.error("Event rejected", extra=details | {"reason": str(error)})
            self._log_lost_claim(is_owner, details)
            return True

        started_at = time.monotonic()
        try:
            async with asyncio.timeout(self._settings.outbox_operation_timeout_seconds):
                entry_id = await self._stream.add(message)
        # TimeoutError is a kind of OSError.
        except (RedisError, OSError) as error:
            # Only the type: the message may contain the address of the server.
            error_type = type(error).__name__
            delay = calculate_retry_delay(
                event.attempt_count + 1,
                self._settings.outbox_retry_base_seconds,
                self._settings.outbox_retry_max_seconds,
            )
            async with self._transaction() as outbox:
                is_owner = await outbox.schedule_retry(
                    event.id, token, timedelta(seconds=delay), error_type
                )
            logger.warning(
                "Publishing failed, retry scheduled",
                extra=details
                | {"error_type": error_type, "retry_in_seconds": round(delay, 2)},
            )
            self._log_lost_claim(is_owner, details)
            return False

        details["entry_id"] = entry_id
        try:
            async with self._transaction() as outbox:
                is_owner = await outbox.mark_published(event.id, token)
        except Exception:
            logger.warning("Event sent but not recorded, will repeat", extra=details)
            raise
        duration_ms = round((time.monotonic() - started_at) * 1000, 1)
        logger.info("Event published", extra=details | {"duration_ms": duration_ms})
        self._log_lost_claim(is_owner, details)
        return True

    # Opens one short transaction.
    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[OutboxRepository]:
        """Provide a repository whose changes are committed at the end.

        The time limit covers connecting, all queries and the commit. Without it,
        a PostgreSQL server that accepts connections but never answers would
        block the publisher forever.

        Yields:
            A repository for this transaction.

        Raises:
            TimeoutError: If the transaction took too long.
        """
        async with (
            asyncio.timeout(self._settings.outbox_operation_timeout_seconds),
            self._session_factory.begin() as session,
        ):
            yield OutboxRepository(session)

    # Reports what was claimed.
    def _log_claim(self, events: Sequence[ClaimedEvent]) -> None:
        """Log the number of events, and separately those that were abandoned.

        Args:
            events: Events that were just claimed.
        """
        logger.info(
            "Events claimed",
            extra={"publisher": self._publisher_id, "events": len(events)},
        )
        for event in events:
            if event.was_abandoned:
                logger.warning(
                    "Expired claim recovered",
                    extra={
                        "publisher": self._publisher_id,
                        "event_id": str(event.id),
                        "order_id": str(event.order_id),
                    },
                )

    # Reports that another publisher took over an event.
    @staticmethod
    def _log_lost_claim(is_owner: bool, details: dict[str, object]) -> None:
        """Log a warning if the result could not be recorded.

        Args:
            is_owner: Whether the claim was still ours.
            details: Values that identify the event.
        """
        if not is_owner:
            logger.warning("Claim lost, result not recorded", extra=details)
