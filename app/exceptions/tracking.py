"""Reasons a tracking stream cannot be opened."""

from app.exceptions.base import ApplicationError


# Raised when a stream cannot be opened at the moment.
class TrackingUnavailableError(ApplicationError):
    """The order cannot be read, the server is full, or it is about to stop."""

    message = "Service temporarily unavailable, please try again"
