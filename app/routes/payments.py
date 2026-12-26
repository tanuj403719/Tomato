"""Payment webhook endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status

from app.controllers.payments import PaymentController
from app.dependencies.payments import get_payment_controller
from app.schemas.common import ErrorResponse
from app.schemas.payments import (
    PaymentWebhookResponse,
    payment_webhook_request_schema,
)

router = APIRouter(prefix="/api/payments", tags=["Payments"])


# Handles POST /api/payments/webhook.
@router.post(
    "/webhook",
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "The body is not valid JSON",
        },
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The signature is missing, malformed, wrong or too old",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The order does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "The event ID was used for other content, or the order "
            "is cancelled",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ErrorResponse,
            "description": "A field is missing or invalid, or the amount is not "
            "the order total",
        },
    },
    # The body is read as raw bytes, so its format is documented by hand.
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": payment_webhook_request_schema()}
            },
        }
    },
)
async def receive_payment_webhook(
    request: Request,
    controller: Annotated[PaymentController, Depends(get_payment_controller)],
    x_signature: Annotated[
        str | None,
        Header(alias="X-Signature", description="t=UNIX_TIMESTAMP,v1=HEX_SIGNATURE"),
    ] = None,
) -> PaymentWebhookResponse:
    """Receive a signed payment event.

    `v1` is HMAC-SHA256 over the timestamp, a dot and the raw request body.
    A successful payment changes only the order's payment state: it does not
    accept the order or start rider dispatch.
    """
    return await controller.handle_webhook(await request.body(), x_signature)
