"""Reasons a request of an operator can be rejected."""

from app.exceptions.base import ApplicationError, RateLimitError


# Raised when a request needs an operator and there is none.
class OperatorSignInRequiredError(ApplicationError):
    """The operator's cookie is missing, wrong or too old."""

    message = "Operator sign-in required"


# Raised when the operator code is wrong.
class InvalidOperatorCodeError(ApplicationError):
    """Somebody does not know the operator code."""

    message = "The operator code is not correct"


# Raised when somebody tries too often.
class OperatorRateLimitError(RateLimitError):
    """Too many attempts to sign in within some time."""
