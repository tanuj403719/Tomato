"""Tests of the mapping from errors to HTTP status codes."""

from app.exceptions.base import ApplicationError, RateLimitError
from app.exceptions.handlers import ERROR_STATUS_CODES
from app.exceptions.payments import PaymentWebhookError


# Checks that no error was forgotten.
def test_every_error_has_a_status_code() -> None:
    """A new error class without a status code would cause a 500 response."""
    # These only group others and are never raised themselves.
    groups = {PaymentWebhookError, RateLimitError}
    raised = set(ApplicationError.__subclasses__()) - groups
    raised |= {error for group in groups for error in group.__subclasses__()}

    assert raised == set(ERROR_STATUS_CODES)
