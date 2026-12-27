"""Database operations used when processing payments."""

import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, PaymentEvent
from app.models.enums import PaymentStatus


# Reads and writes payment data. It never commits: the service does.
class PaymentRepository:
    """Queries for payment events and the orders they pay for."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Finds the fingerprint of an event that was recorded earlier.
    async def find_event_fingerprint(self, external_event_id: str) -> str | None:
        """Look up a recorded event.

        Args:
            external_event_id: ID chosen by the payment sender.

        Returns:
            The fingerprint of its content, or None if it is not recorded.
        """
        return await self._session.scalar(
            select(PaymentEvent.request_fingerprint).where(
                PaymentEvent.external_event_id == external_event_id
            )
        )

    # Loads an order and keeps others from changing it.
    async def lock_order(self, order_id: uuid.UUID) -> Order | None:
        """Load an order with ``SELECT ... FOR UPDATE``.

        Other transactions that want to lock or change this order wait until
        the current transaction ends.

        Args:
            order_id: Order to lock.

        Returns:
            The order in its latest committed state, or None if unknown.
        """
        return await self._session.scalar(
            select(Order).where(Order.id == order_id).with_for_update()
        )

    # Records an event unless its ID is already taken.
    async def add_event_if_new(self, event: dict[str, object]) -> bool:
        """Insert a payment event in one atomic step.

        If another transaction is inserting the same ID, PostgreSQL waits for
        it to finish before deciding.

        Args:
            event: Column values of the new row.

        Returns:
            True if the row was inserted, False if the ID already exists.
        """
        inserted_id = await self._session.scalar(
            insert(PaymentEvent)
            .values(event)
            .on_conflict_do_nothing(index_elements=["external_event_id"])
            .returning(PaymentEvent.id)
        )
        return inserted_id is not None

    # Marks an order as paid.
    async def mark_order_paid(self, order: Order, time_to_accept: timedelta) -> None:
        """Set the payment status and time, and start the time of the restaurant.

        This is the only place that writes the deadline. It is called only for the first
        payment, so a repeated payment event can never give the restaurant more time.

        Args:
            order: Order that was locked by ``lock_order``.
            time_to_accept: How long the restaurant can decide.
        """
        order.payment_status = PaymentStatus.SUCCEEDED
        # now() is the same moment in both, so the time is exact.
        order.paid_at = func.now()
        order.acceptance_deadline = func.now() + time_to_accept
        await self._session.flush()
        # PostgreSQL chose both times. Without this line, the order in the memory of
        # this request does not know them, and the answer to the customer would fail.
        await self._session.refresh(order, ["paid_at", "acceptance_deadline"])
