"""Rules for following an order live."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import Actor
from app.core.sse import HEARTBEAT, format_event
from app.db.postgres import is_postgres_outage
from app.exceptions.tracking import TrackingUnavailableError
from app.models import Order
from app.models.enums import OrderStatus, PaymentStatus
from app.schemas.tracking import StreamClosed, TrackingProblem, TrackingState
from app.services.orders import OrderService
from app.services.tracking_gateway import TrackingClient, TrackingGateway

logger = logging.getLogger(__name__)


# Decides when a stream has nothing more to tell.
def is_finished(state: TrackingState) -> bool:
    """Check whether something about an order can still change by itself.

    A cancelled order is not finished until its refund is. The customer keeps watching,
    and learns without a click when the money is back.

    Args:
        state: Newest state of the order.
    """
    if state.status is OrderStatus.CANCELLED:
        return state.payment_status is not PaymentStatus.REFUND_PENDING
    return state.status is OrderStatus.DELIVERED


# Turns the events of one client into text.
async def stream_events(
    client: TrackingClient,
    first: TrackingState,
    expires_at: float,
    heartbeat_seconds: float,
) -> AsyncIterator[str]:
    """Produce everything that a stream sends, from the first to the last event.

    Args:
        client: Mailbox with the news.
        first: State to begin with.
        expires_at: Unix time at which the token of the customer ends. A stream
            must not be a way to stay logged in for longer.
        heartbeat_seconds: Longest silence.

    Yields:
        Complete events and heartbeats.
    """
    yield format_event("snapshot", first)
    state = first
    while not is_finished(state):
        remaining = expires_at - time.time()
        if remaining <= 0:
            yield format_event("closed", StreamClosed(reason="token_expired"))
            return
        try:
            async with asyncio.timeout(min(heartbeat_seconds, remaining)):
                event = await client.get()
        except TimeoutError:
            # Needs neither PostgreSQL nor Redis.
            yield HEARTBEAT
            continue
        if isinstance(event, StreamClosed):
            yield format_event("closed", event)
            return
        if isinstance(event, TrackingProblem):
            yield format_event("tracking_unavailable", event)
            continue
        state = event
        if not is_finished(state):
            yield format_event("tracking_update", state)
    yield format_event("completed", state)


# Opens and closes streams.
class TrackingService:
    """Decides who may follow an order, and connects them to the gateway."""

    # Stores what is needed to open a stream.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        create_order_service: Callable[[AsyncSession], OrderService],
        gateway: TrackingGateway,
        timeout_seconds: float,
        heartbeat_seconds: float,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates the session for the first check. The usual
                session of a request would live as long as the stream.
            create_order_service: Builds the service that knows who may see an
                order.
            gateway: The shared gateway of this process.
            timeout_seconds: Longest time for the check, and for the first state.
            heartbeat_seconds: Longest silence in a stream.
        """
        self._session_factory = session_factory
        self._create_order_service = create_order_service
        self._gateway = gateway
        self._timeout = timeout_seconds
        self._heartbeat = heartbeat_seconds

    # Opens one stream.
    async def open_stream(
        self, customer: Actor, expires_at: float, order_id: uuid.UUID
    ) -> tuple[AsyncIterator[str], Callable[[], None]]:
        """Check everything that can be refused, then start to follow the order.

        The first state is ready before this returns. Until then, a problem can
        still be reported with a proper HTTP status. Afterwards, the status 200 is
        already sent.

        Args:
            customer: The authenticated customer.
            expires_at: Unix time at which their token ends.
            order_id: Order from the URL.

        Returns:
            The events, and a function that must be called at the end.

        Raises:
            OrderNotFoundError: If the order does not exist.
            OrderAccessDeniedError: If it belongs to another customer.
            TrackingUnavailableError: If the state cannot be read now, or if there
                are too many streams.
        """
        order = await self._load_order(customer, order_id)
        client = self._gateway.register(order)
        try:
            async with asyncio.timeout(self._timeout):
                first = await client.get()
            if not isinstance(first, TrackingState):
                raise TrackingUnavailableError
        except BaseException as error:
            # Also if the task was cancelled: nobody else would clean up.
            self._gateway.unregister(client)
            if isinstance(error, TimeoutError):
                raise TrackingUnavailableError from error
            raise
        logger.info("Tracking stream opened", extra=self._details(order_id))

        # Ends the stream.
        def close() -> None:
            """Remove the client from the gateway."""
            self._gateway.unregister(client)
            logger.info("Tracking stream closed", extra=self._details(order_id))

        return stream_events(client, first, expires_at, self._heartbeat), close

    # Loads the order if the customer may see it.
    async def _load_order(self, customer: Actor, order_id: uuid.UUID) -> Order:
        """Check the owner with a short database session.

        Args:
            customer: The authenticated customer.
            order_id: Order from the URL.

        Returns:
            The order. Its connection was already returned to the pool.
        """
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._session_factory() as session,
            ):
                return await self._create_order_service(session).get_order(
                    customer, order_id
                )
        except Exception as error:
            if not is_postgres_outage(error):
                raise
            logger.warning(
                "Tracking not opened", extra={"error_type": type(error).__name__}
            )
            raise TrackingUnavailableError from error

    # Collects what is worth logging.
    def _details(self, order_id: uuid.UUID) -> dict[str, object]:
        """Describe a stream without private data.

        Args:
            order_id: Order of the stream.
        """
        return {
            "order_id": str(order_id),
            "open_streams": self._gateway.stream_count,
        }
