"""Handling of payment webhook requests."""

import json
import time
from decimal import Decimal
from typing import Any, NoReturn

from pydantic import SecretStr, ValidationError

from app.core.webhook_security import verify_signature
from app.exceptions.payments import InvalidPayloadError, MalformedJsonError
from app.schemas.payments import (
    PAYMENT_SUCCEEDED,
    PaymentSucceededData,
    PaymentWebhookEvent,
    PaymentWebhookResponse,
    PaymentWebhookResult,
)
from app.services.payments import PaymentService


# Refuses values that Python accepts but the JSON standard does not.
def _reject_constant(_name: str) -> NoReturn:
    """Refuse NaN and Infinity, which json.loads would otherwise allow.

    Args:
        _name: The constant that was found.

    Raises:
        ValueError: Always.
    """
    raise ValueError("not a JSON number")


# Converts a signed request body into Python data.
def _parse_json(raw_body: bytes) -> Any:
    """Parse JSON while keeping numbers exact.

    Args:
        raw_body: Request body whose signature has been verified.

    Returns:
        The parsed value, with every number as a ``Decimal``.

    Raises:
        MalformedJsonError: If the body is not valid JSON.
    """
    try:
        # By default 0.1 would become a float, which cannot represent it.
        return json.loads(
            raw_body,
            parse_int=Decimal,
            parse_float=Decimal,
            parse_constant=_reject_constant,
        )
    # RecursionError: extremely deep nesting. ValueError covers bad JSON and
    # bytes that are not valid text.
    except (ValueError, RecursionError):
        raise MalformedJsonError from None


# Turns a webhook request into a call to the payment service.
class PaymentController:
    """Authenticates, parses and dispatches payment webhook requests."""

    # Stores the service and the signature settings.
    def __init__(
        self, service: PaymentService, secret: SecretStr, tolerance_seconds: int
    ) -> None:
        """Create the controller.

        Args:
            service: Service that applies payments.
            secret: Secret shared with the payment sender.
            tolerance_seconds: Accepted age of a signature; zero for any age.
        """
        self._service = service
        self._secret = secret
        self._tolerance_seconds = tolerance_seconds

    # Handles one webhook request from start to finish.
    async def handle_webhook(
        self, raw_body: bytes, signature_header: str | None
    ) -> PaymentWebhookResponse:
        """Process a payment webhook.

        Args:
            raw_body: Request body, exactly as received.
            signature_header: Value of ``X-Signature``, or None if missing.

        Returns:
            The acknowledgement for the sender.

        Raises:
            ApplicationError: If the request is rejected for any reason.
        """
        # Nothing in the body is looked at until its sender is confirmed.
        verify_signature(
            signature_header,
            raw_body,
            self._secret,
            self._tolerance_seconds,
            current_time=time.time(),
        )

        payload = _parse_json(raw_body)
        try:
            event = PaymentWebhookEvent.model_validate(payload)
            # Acknowledge other event types, or the sender would keep retrying.
            if event.type != PAYMENT_SUCCEEDED:
                return PaymentWebhookResponse(status=PaymentWebhookResult.IGNORED)
            data = PaymentSucceededData.model_validate(event.data)
        except ValidationError as error:
            # Name the fields only. Pydantic's full text repeats the values.
            fields = sorted(
                {str(item["loc"][-1]) for item in error.errors() if item["loc"]}
            )
            details = f": check {', '.join(fields)}" if fields else ""
            raise InvalidPayloadError(
                InvalidPayloadError.message + details
            ) from None

        result = await self._service.process_payment_succeeded(event.id, data)
        return PaymentWebhookResponse(status=result)
