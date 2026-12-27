"""Reasons a request of the demonstration can be rejected."""

from app.exceptions.base import ApplicationError, RateLimitError


# Raised when the access code is wrong.
class InvalidAccessCodeError(ApplicationError):
    """The visitor does not know the access code."""

    message = "The access code is not correct"


# Raised when a request needs a session and there is none.
class DemoSessionRequiredError(ApplicationError):
    """The session cookie is missing, unknown, expired or was ended."""

    message = "There is no active demo session"


# Raised when a request may come from another website.
class DemoHeaderMissingError(ApplicationError):
    """The header that only our own website can send is missing."""

    message = "The X-Demo-Request header is required"


# Raised when an order is not part of the visitor's demonstration.
class DemoScopeError(ApplicationError):
    """The caller or the order does not belong to this demo session."""

    message = "This order is not part of your demo session"


# Raised when somebody tries too often.
class DemoRateLimitError(RateLimitError):
    """Too many attempts, or too many new sessions, within some time."""


# Raised when every place for a demonstration is taken.
class DemoFullError(ApplicationError):
    """The largest number of simultaneous sessions is reached."""

    message = "All demo places are in use. Please try again later."
