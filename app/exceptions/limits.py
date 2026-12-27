"""Reasons to refuse a request that asks too much of the server."""

from app.exceptions.base import ApplicationError, RateLimitError


# Raised when a demonstration sends requests too quickly.
class TooManyRequestsError(RateLimitError):
    """The token bucket of the caller is empty."""


# Raised when a demonstration has used up its orders.
class DemoOrderQuotaError(ApplicationError):
    """A demo session has placed as many orders as it may.

    Waiting does not help, so there is no ``Retry-After``. A new session starts at zero.
    """

    message = (
        "This demo has reached its limit of orders. "
        "End it and start a new one to go on."
    )


# Raised when a demonstration follows too many orders at once.
class TooManyStreamsError(ApplicationError):
    """A demo session has as many open live connections as it may."""

    message = (
        "This demo has too many live connections. Close other tabs that show an order."
    )
