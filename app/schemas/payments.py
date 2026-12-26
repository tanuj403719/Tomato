"""Request and response formats of the payment webhook."""

import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

PAYMENT_SUCCEEDED = "payment.succeeded"

# An exact, non-negative amount with at most two decimal places. strict=True
# accepts only JSON numbers: the controller parses those as Decimal, while a
# string such as "500" or the value true is refused.
Amount = Annotated[
    Decimal,
    Field(strict=True, ge=0, max_digits=10, decimal_places=2),
    WithJsonSchema({"type": "number", "minimum": 0, "multipleOf": 0.01}),
]


# Describes the part of the event that depends on its type.
class PaymentSucceededData(BaseModel):
    """Details of a successful payment."""

    order_id: uuid.UUID
    amount: Amount = Field(description="Paid amount, in the unit of the order total")


# Describes what every payment event has in common.
class PaymentWebhookEvent(BaseModel):
    """A payment event as sent by the payment system.

    ``data`` is validated separately, once the type is known to be supported.
    Unknown extra fields are ignored, so the sender can add some later.
    """

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "id": "payment_event_123",
                "type": PAYMENT_SUCCEEDED,
                "data": {
                    "order_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                    "amount": 500,
                },
            }
        }
    )

    # Printable ASCII only. This also excludes NUL, which PostgreSQL cannot
    # store, and line breaks, which could be used to forge log lines.
    id: str = Field(min_length=1, max_length=255, pattern=r"^[\x21-\x7E]+$")
    type: str = Field(min_length=1, max_length=100)
    data: dict[str, Any]


# Lists what can happen to an event that was not rejected.
class PaymentWebhookResult(StrEnum):
    """Outcome of an acknowledged event."""

    # The order is now paid.
    PROCESSED = "processed"
    # This exact event was handled before; nothing changed.
    DUPLICATE = "duplicate"
    # A different event had already paid the order; recorded, nothing changed.
    ALREADY_PAID = "already_paid"
    # The event type is not one we use.
    IGNORED = "ignored"


# Describes the response to an acknowledged event.
class PaymentWebhookResponse(BaseModel):
    """Acknowledgement that tells the sender not to retry."""

    status: PaymentWebhookResult


# Builds the documentation of the request body.
def payment_webhook_request_schema() -> dict[str, Any]:
    """Return the JSON schema of the webhook body for Swagger UI.

    The endpoint reads raw bytes, so FastAPI cannot work this out by itself.

    Returns:
        The event schema with the details of ``data`` filled in.
    """
    schema = PaymentWebhookEvent.model_json_schema()
    schema["properties"]["data"] = PaymentSucceededData.model_json_schema()
    return schema
