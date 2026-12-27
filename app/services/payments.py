"""Business rules for payment events."""

import hashlib
import json
import logging
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.orders import OrderNotFoundError
from app.exceptions.payments import (
    AmountMismatchError,
    EventConflictError,
    OrderNotPayableError,
)
from app.models.enums import OrderStatus, PaymentStatus
from app.repositories.payments import PaymentRepository
from app.schemas.payments import (
    PAYMENT_SUCCEEDED,
    PaymentSucceededData,
    PaymentWebhookResult,
)
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Summarises the content of an event for later comparison.
def fingerprint_payment(data: PaymentSucceededData) -> str:
    """Hash the parts of an event that matter.

    Formatting and unknown fields are left out, so a retry that is written
    slightly differently still counts as the same event.

    Args:
        data: Validated payment details.

    Returns:
        A SHA-256 hash as 64 hexadecimal characters.
    """
    # Two fixed decimals make 500, 500.0 and 500.00 identical.
    content = [PAYMENT_SUCCEEDED, str(data.order_id), f"{data.amount:.2f}"]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


# Applies successful payments to orders.
class PaymentService:
    """Processes payment events, each in a single transaction."""

    # Stores what is needed to process an event.
    def __init__(
        self,
        session: AsyncSession,
        repository: PaymentRepository,
        notifier: TrackingNotifier,
        time_to_accept: timedelta,
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control the transaction.
            repository: Payment queries that use the same session.
            notifier: Tells customers who are watching about changes.
            time_to_accept: How long a restaurant can accept a paid order.
        """
        self._session = session
        self._repository = repository
        self._notifier = notifier
        self._time_to_accept = time_to_accept

    # Applies one successful payment.
    async def process_payment_succeeded(
        self, event_id: str, data: PaymentSucceededData
    ) -> PaymentWebhookResult:
        """Record a payment event and mark its order as paid.

        The restaurant still has to accept the order, and its time to do so begins now.
        Rider dispatch starts only when the order becomes READY.

        Args:
            event_id: ID chosen by the payment sender.
            data: Validated payment details.

        Returns:
            Whether the event was applied, repeated, or not needed.

        Raises:
            EventConflictError: If the ID was used before for other content.
            OrderNotFoundError: If the order does not exist.
            AmountMismatchError: If the amount is not the order total.
            OrderNotPayableError: If the order was cancelled unpaid.
        """
        fingerprint = fingerprint_payment(data)
        log_details = {"event_id": event_id, "order_id": str(data.order_id)}

        # begin() commits when the block ends normally. Any exception rolls
        # back everything done inside it.
        async with self._session.begin():
            # Answers ordinary retries without locking anything. It is only a
            # shortcut: add_event_if_new gives the real guarantee.
            recorded = await self._repository.find_event_fingerprint(event_id)
            if recorded is not None:
                return self._handle_repeated_event(recorded, fingerprint)

            # Lock the order before inserting the event. The insert takes a
            # weaker lock on the same order through its foreign key, and two
            # events doing it the other way round could deadlock.
            order = await self._repository.lock_order(data.order_id)
            if order is None:
                raise OrderNotFoundError
            if data.amount != order.total_amount:
                logger.warning("Payment amount mismatch", extra=log_details)
                raise AmountMismatchError

            # Also true after a refund. A late or repeated event must never turn a
            # refunded order into a paid one.
            already_paid = order.payment_status is not PaymentStatus.PENDING
            is_new = await self._repository.add_event_if_new(
                {
                    "external_event_id": event_id,
                    "order_id": order.id,
                    "event_type": PAYMENT_SUCCEEDED,
                    "amount": data.amount,
                    "request_fingerprint": fingerprint,
                }
            )
            # Another request recorded the same event while this one waited.
            if not is_new:
                recorded = await self._repository.find_event_fingerprint(event_id)
                return self._handle_repeated_event(recorded, fingerprint)

            if already_paid:
                # Possibly a double charge. The event is kept so that a person
                # can investigate, and the original paid_at stays untouched.
                logger.warning("Order was already paid", extra=log_details)
                return PaymentWebhookResult.ALREADY_PAID
            if order.current_status is OrderStatus.CANCELLED:
                # Raising also undoes the insert above.
                logger.warning("Payment for a cancelled order", extra=log_details)
                raise OrderNotPayableError

            await self._repository.mark_order_paid(order, self._time_to_accept)

        # Logged after the block, so only once the change is really committed.
        logger.info("Payment recorded", extra=log_details)
        await self._notifier.order_changed(data.order_id)
        return PaymentWebhookResult.PROCESSED

    # Decides whether a known event ID is a retry or a mistake.
    @staticmethod
    def _handle_repeated_event(
        recorded_fingerprint: str | None, fingerprint: str
    ) -> PaymentWebhookResult:
        """Compare a repeated event with the recorded one.

        Args:
            recorded_fingerprint: Fingerprint stored with the event ID.
            fingerprint: Fingerprint of the event received now.

        Returns:
            ``DUPLICATE`` if both have the same content.

        Raises:
            EventConflictError: If the content differs.
        """
        if recorded_fingerprint != fingerprint:
            raise EventConflictError
        return PaymentWebhookResult.DUPLICATE
