"""Reasons a caller can be refused."""

from app.exceptions.base import ApplicationError


# Raised when we do not know who the caller is.
class AuthenticationError(ApplicationError):
    """The token is missing, invalid or expired, or its actor is unknown."""

    message = "Invalid token"


# Raised when we know the caller, but the action is not for them.
class PermissionDeniedError(ApplicationError):
    """The caller's role does not allow this action."""

    message = "Your role is not allowed to do this"
