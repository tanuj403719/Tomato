"""Reasons a payment webhook can be rejected."""

from app.exceptions.base import ApplicationError


# Parent of the errors that only payment webhooks can cause.
class PaymentWebhookError(ApplicationError):
    """A payment webhook that cannot be accepted."""

    message = "Payment webhook rejected"


# Raised when a request cannot be proven to come from the payment sender.
class InvalidSignatureError(PaymentWebhookError):
    """The signature is missing, malformed, too old or wrong.

    The message never says which, because that would help an attacker.
    """

    message = "Invalid webhook signature"


# Raised when the body is not JSON.
class MalformedJsonError(PaymentWebhookError):
    """The signed body is not valid JSON."""

    message = "Request body is not valid JSON"


# Raised when the JSON does not have the agreed fields.
class InvalidPayloadError(PaymentWebhookError):
    """The JSON lacks a required field or contains an invalid value."""

    message = "Invalid payment event"


# Raised when the paid amount is not the order total.
class AmountMismatchError(PaymentWebhookError):
    """The paid amount differs from the order total."""

    message = "Payment amount does not match the order total"


# Raised when an event ID was already used for something else.
class EventConflictError(PaymentWebhookError):
    """An event ID was reused with different content."""

    message = "Event ID was already used with different content"


# Raised when an order can no longer be paid for.
class OrderNotPayableError(PaymentWebhookError):
    """The order was cancelled before the payment event arrived."""

    message = "Order can no longer be paid"
