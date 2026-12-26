"""Tests of the mapping from errors to HTTP status codes."""

from app.exceptions.base import ApplicationError
from app.exceptions.handlers import ERROR_STATUS_CODES
from app.exceptions.payments import PaymentWebhookError


# Checks that no error was forgotten.
def test_every_error_has_a_status_code() -> None:
    """A new error class without a status code would cause a 500 response."""
    # PaymentWebhookError only groups others and is never raised itself.
    raised = set(ApplicationError.__subclasses__()) - {PaymentWebhookError}
    raised |= set(PaymentWebhookError.__subclasses__())

    assert raised == set(ERROR_STATUS_CODES)
