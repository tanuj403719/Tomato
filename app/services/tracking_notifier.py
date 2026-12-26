"""Announces changes to customers who are watching."""

import asyncio
import logging
import uuid

from redis.exceptions import RedisError

from app.repositories.tracking_pubsub import TrackingPublisher

logger = logging.getLogger(__name__)


# Sends notifications that nobody depends on.
class TrackingNotifier:
    """Tells tracking gateways that an order has changed.

    This is a courtesy, not a duty (best effort). PostgreSQL already has the
    change, and every gateway also looks by itself every few seconds. So a lost
    notification only delays what a customer sees.
    """

    # Stores the publisher and the limit.
    def __init__(self, publisher: TrackingPublisher, timeout_seconds: float) -> None:
        """Create the notifier.

        Args:
            publisher: Access to the channels.
            timeout_seconds: Longest time one notification may take.
        """
        self._publisher = publisher
        self._timeout = timeout_seconds

    # Announces that an order has changed.
    async def order_changed(self, order_id: uuid.UUID) -> None:
        """Send a notification and never fail.

        Call this only after the transaction was committed. Otherwise a gateway
        could look too early and see the old state, or announce a change that is
        undone. It also keeps the database locks short.

        Args:
            order_id: Order that was changed.
        """
        try:
            async with asyncio.timeout(self._timeout):
                await self._publisher.publish_order_change(order_id)
        except (RedisError, OSError) as error:  # TimeoutError is an OSError.
            # Only the type: the message may contain the address of the server.
            logger.warning(
                "Tracking notification not sent",
                extra={
                    "order_id": str(order_id),
                    "error_type": type(error).__name__,
                },
            )
