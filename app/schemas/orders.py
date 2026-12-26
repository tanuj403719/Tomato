"""Request and response formats of the order API."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, WithJsonSchema

from app.models import Order
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.schemas.common import Location

# Spaces around the text are removed before its length is checked, so an
# address of only spaces is refused. PostgreSQL cannot store the NUL character.
Address = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]+$"
    ),
]

# Decimal is exact, unlike float. The limits are those of the database column.
OrderTotal = Annotated[
    Decimal,
    Field(gt=0, max_digits=10, decimal_places=2),
    WithJsonSchema({"type": "number", "exclusiveMinimum": 0, "multipleOf": 0.01}),
]


# Describes an order that a customer wants to place.
class CreateOrderRequest(BaseModel):
    """A new order.

    There is no customer ID: the customer is whoever the token belongs to.
    Unknown fields, including a customer ID, are ignored.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "restaurant_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                "delivery_address": "221 Sector 3, Dwarka, New Delhi",
                "delivery_location": {"lat": 28.6, "lng": 77.04},
                "total": 500,
            }
        }
    )

    restaurant_id: uuid.UUID
    delivery_address: Address
    delivery_location: Location
    total: OrderTotal = Field(description="Exact price, at most two decimal places")


# Describes a requested status change.
class UpdateOrderStatusRequest(BaseModel):
    """The status an order should have."""

    model_config = ConfigDict(json_schema_extra={"example": {"status": "ACCEPTED"}})

    status: OrderStatus = Field(
        description="ACCEPTED, READY, PICKED_UP or DELIVERED. PLACED and CANCELLED "
        "are known statuses, but cannot be requested."
    )


# Describes an order to its customer, restaurant or rider.
class OrderResponse(BaseModel):
    """The current state of an order."""

    id: uuid.UUID
    status: OrderStatus
    # A JSON number, because the payment webhook accepts only numbers. Every
    # amount we store has at most ten digits, which a float shows exactly.
    total: float
    payment_status: PaymentStatus
    dispatch_status: DispatchStatus
    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    rider_id: uuid.UUID | None
    delivery_address: str
    delivery_location: Location
    paid_at: datetime | None
    created_at: datetime
    updated_at: datetime

    # Translates a database row into the public format.
    @classmethod
    def from_order(cls, order: Order) -> Self:
        """Build the response for an order.

        Naming each field keeps internal ones, such as the idempotency key,
        from being published by accident.

        Args:
            order: Loaded order.

        Returns:
            The response body.
        """
        return cls(
            id=order.id,
            status=order.current_status,
            total=float(order.total_amount),
            payment_status=order.payment_status,
            dispatch_status=order.dispatch_status,
            customer_id=order.customer_id,
            restaurant_id=order.restaurant_id,
            rider_id=order.rider_id,
            delivery_address=order.delivery_address,
            delivery_location=Location(
                lat=order.delivery_latitude, lng=order.delivery_longitude
            ),
            paid_at=order.paid_at,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )
