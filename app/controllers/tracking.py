"""Handling of tracking requests."""

import uuid

from app.core.security import VerifiedToken
from app.core.sse import EventStreamResponse
from app.services.tracking import TrackingService


# Turns a tracking request into a stream.
class TrackingController:
    """Handles requests of customers who follow an order."""

    # Stores the service.
    def __init__(self, service: TrackingService, send_timeout_seconds: float) -> None:
        """Create the controller.

        Args:
            service: Service that opens streams.
            send_timeout_seconds: Longest time for handing over one event.
        """
        self._service = service
        self._send_timeout = send_timeout_seconds

    # Handles one request.
    async def track_order(
        self, token: VerifiedToken, order_id: uuid.UUID
    ) -> EventStreamResponse:
        """Open a stream for the customer who sent the request.

        Args:
            token: Verified token of a customer.
            order_id: Order from the URL.

        Returns:
            A response that stays open until the tracking ends.
        """
        events, close = await self._service.open_stream(
            token.actor, token.expires_at, order_id
        )
        return EventStreamResponse(events, close, self._send_timeout)
