"""Rules for cancelling paid orders that the restaurant does not prepare.

Payment and preparation are two steps of one larger process. PostgreSQL cannot undo the
first one when the second one fails, because the payment happened long ago, and in
another system. So the failure starts a second step that balances the first one: a
refund. This idea is called the Saga pattern, and the refund its compensation.
"""

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models import Order
from app.models.enums import CancellationReason, RejectionReason
from app.repositories.orders import OrderRepository
from app.repositories.refunds import RefundRepository
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Cancels an order and orders the refund, both or neither.
async def cancel_paid_order(
    session: AsyncSession,
    order: Order,
    reason: CancellationReason,
    rejection_reason: RejectionReason | None = None,
) -> None:
    """Cancel an order and write down that its money must go back.

    This is the only place that cancels orders. Both changes belong to the transaction
    of the caller. If the program ends in the middle, PostgreSQL undoes both. There is
    never a cancelled order without a refund, and never a refund for an order that goes
    on.

    Args:
        session: Session of the current transaction.
        order: Paid order that was locked, and is still PLACED.
        reason: Why it is cancelled.
        rejection_reason: What the restaurant said, if it rejected the order.
    """
    await OrderRepository(session).cancel(order, reason, rejection_reason)
    await RefundRepository(session).add(order, reason)


# Cancels orders that no restaurant has accepted in time.
class AcceptanceTimeoutService:
    """Finds paid orders whose deadline has passed, and cancels them.

    The deadline is a column in PostgreSQL. Nothing about it is in the memory of a
    program, so a restart or a crash forgets nothing. The next worker that looks finds
    the order. Redis is not needed either.

    Customers and restaurants do not depend on how quickly this happens. The API itself
    refuses to accept an order after its deadline, whether or not a worker was here.
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        notifier: TrackingNotifier,
        settings: Settings,
        worker_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            notifier: Tells customers who are watching about the cancellation.
            settings: Settings with the limits of the worker.
            worker_id: Name of this worker in the logs.
        """
        self._session_factory = session_factory
        self._notifier = notifier
        self._worker_id = worker_id
        self._timeout = settings.dispatch_operation_timeout_seconds
        self._limit = settings.dispatch_job_batch_size

    # Cancels one batch.
    async def cancel_expired_orders(self, stop: asyncio.Event) -> bool:
        """Cancel the orders that have been overdue for the longest time.

        Several workers can do this at the same time. Each one locks its orders and
        passes over those of the others. An order that a restaurant is accepting at this
        moment is locked too, so it is passed over as well. If the acceptance succeeds,
        the order is no longer PLACED, and nobody finds it here again.

        All orders of a batch are saved together. After a crash, PostgreSQL has undone
        the whole batch, and the next round starts again.

        Args:
            stop: Not needed: one round is a single short transaction.

        Returns:
            True if there may be more overdue orders.

        Raises:
            Exception: Any outage of PostgreSQL. The next round tries again.
        """
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            orders = await OrderRepository(session).lock_overdue_orders(self._limit)
            for order in orders:
                await cancel_paid_order(
                    session, order, CancellationReason.RESTAURANT_ACCEPTANCE_TIMEOUT
                )
            # Read here, because the orders cannot be used after the session.
            order_ids = [order.id for order in orders]

        for order_id in order_ids:
            logger.info(
                "Order cancelled, the restaurant did not answer in time",
                extra={"worker": self._worker_id, "order_id": str(order_id)},
            )
        # Together, so that a slow Redis delays the next round only once.
        await asyncio.gather(*map(self._notifier.order_changed, order_ids))
        return len(order_ids) == self._limit
