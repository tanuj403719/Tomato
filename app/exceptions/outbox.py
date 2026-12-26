"""Problems found while publishing outbox events."""


# Raised when an event can never be published as it is.
class InvalidEventError(Exception):
    """An event lacks a required value or contradicts itself.

    This is not an ``ApplicationError``: a background worker has no caller who
    could receive an HTTP response.
    """
