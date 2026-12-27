"""Content of the events in a tracking stream."""

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field

from app.models import Order
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OrderStatus,
    PaymentStatus,
)
from app.repositories.rider_locations import RiderPosition


# Describes where the rider was seen.
class RiderLocation(BaseModel):
    """The latest known position of a rider, and when it was recorded."""

    lat: float
    lng: float
    recorded_at: datetime = Field(description="Time according to the server")


# Describes the complete state that a customer can see.
class TrackingState(BaseModel):
    """An order as its customer follows it.

    Every event contains the complete state, so a client can always replace what
    it had before. Two equal states are not sent twice.
    """

    order_id: uuid.UUID
    status: OrderStatus
    payment_status: PaymentStatus
    dispatch_status: DispatchStatus
    cancellation_reason: CancellationReason | None
    rider_id: uuid.UUID | None
    rider_location: RiderLocation | None = Field(
        description="Last known position. Old if rider_online is false"
    )
    rider_online: bool | None = Field(
        description="null if there is no rider to follow, or if it is unknown"
    )
    updated_at: datetime = Field(description="Last change of the order itself")

    # Combines an order with the position of its rider.
    @classmethod
    def from_order(
        cls,
        order: Order,
        position: RiderPosition | None = None,
        rider_online: bool | None = None,
    ) -> Self:
        """Build the state of an order.

        Args:
            order: Loaded order.
            position: Position of its rider, if the customer may see it.
            rider_online: Whether the rider is online, if that is known.

        Returns:
            The state as shown to the customer.
        """
        location = position and RiderLocation(
            lat=position.latitude,
            lng=position.longitude,
            recorded_at=position.last_seen_at,
        )
        return cls(
            order_id=order.id,
            status=order.current_status,
            payment_status=order.payment_status,
            dispatch_status=order.dispatch_status,
            cancellation_reason=order.cancellation_reason,
            rider_id=order.rider_id,
            rider_location=location,
            rider_online=rider_online,
            updated_at=order.updated_at,
        )


# Tells the client that the last state may be outdated.
class TrackingProblem(BaseModel):
    """A temporary problem. The stream stays open and continues by itself."""

    detail: str = "Tracking is temporarily unavailable"


# Tells the client why the server ends the stream before the delivery.
class StreamClosed(BaseModel):
    """The client may open a new stream, after ``token_expired`` with a new token."""

    reason: Literal["token_expired", "server_shutdown"]
