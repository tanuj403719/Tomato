"""Problems found while dispatching orders.

These are not ``ApplicationError``s: a background worker has no caller who could
receive an HTTP response.
"""


# Raised when a stream message can never be handled.
class InvalidMessageError(Exception):
    """A message lacks a value, contradicts our data or has an unknown format."""


# Raised when Redis did not answer as expected.
class RedisUnavailableError(Exception):
    """A Redis command failed or took too long.

    PostgreSQL and Redis can both raise ``TimeoutError``. This class records
    which of them caused the problem.
    """
