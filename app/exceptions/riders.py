"""Reasons a rider request can be rejected."""

from app.exceptions.base import ApplicationError


# Raised when a rider does not exist.
class RiderNotFoundError(ApplicationError):
    """No rider has the requested ID."""

    message = "Rider not found"


# Raised when a rider acts for someone else.
class RiderAccessDeniedError(ApplicationError):
    """The rider in the URL is not the authenticated rider."""

    message = "You can only update your own location"
