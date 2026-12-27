"""Common parent of the application's own errors."""


# Parent of every error that is reported to the caller.
class ApplicationError(Exception):
    """A request that cannot be fulfilled, for a reason we expected.

    Subclasses describe what went wrong without mentioning HTTP, so services
    can raise them. ``app/exceptions/handlers.py`` chooses the status codes.

    Attributes:
        message: Explanation that is safe to send back to the caller.
    """

    message = "Request rejected"

    # Allows a more specific explanation than the default of the class.
    def __init__(self, message: str | None = None) -> None:
        """Create the error.

        Args:
            message: Explanation for the caller. It must not contain secrets,
                tokens, signatures or received values.
        """
        self.message = message or self.message
        super().__init__(self.message)


# Parent of the errors about too many attempts.
class RateLimitError(ApplicationError):
    """Somebody tried too often within some time."""

    # Adds how long to wait, which the response passes on.
    def __init__(self, message: str, retry_after_seconds: int) -> None:
        """Create the error.

        Args:
            message: Explanation for the caller.
            retry_after_seconds: When another attempt makes sense.
        """
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
