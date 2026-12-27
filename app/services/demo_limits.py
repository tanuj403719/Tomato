"""Limits for demonstrations, so that no visitor can take the server from the others.

They apply only to demonstrations. Ordinary customers, restaurants and riders have no
``demo_session_id`` in their token, so nothing changes for them.
"""

import uuid

from app.core.config import Settings
from app.core.rate_limit import RateLimiter
from app.core.security import Actor
from app.exceptions.limits import TooManyRequestsError


# Refuses requests of demonstrations that arrive too quickly.
class DemoLimits:
    """The buckets of one API process.

    They are kept in memory. So they work while PostgreSQL or Redis is down, and never
    refuse a request because something else is broken.
    """

    # Creates the limiters.
    def __init__(self, settings: Settings) -> None:
        """Create all limiters, without any buckets.

        Args:
            settings: Settings with the ``demo_..._per_second`` values.
        """
        self._requests = RateLimiter(settings.demo_requests_per_second)
        self._operations = RateLimiter(settings.demo_operations_per_second)
        self._locations = RateLimiter(settings.demo_locations_per_second)
        self._acceptances = RateLimiter(settings.demo_acceptances_per_second)

    # Counts anything a demonstration asks for.
    def count_request(self, demo_session_id: uuid.UUID) -> None:
        """Count one request of a demonstration, whichever of its actors sent it.

        Args:
            demo_session_id: The demonstration.

        Raises:
            TooManyRequestsError: If there were too many.
        """
        self._take(self._requests, demo_session_id)

    # Counts a question of the control center.
    def count_operations_request(self, demo_session_id: uuid.UUID) -> None:
        """Count one question about a demonstration. The answers need several queries.

        Args:
            demo_session_id: The demonstration.

        Raises:
            TooManyRequestsError: If there were too many.
        """
        self._take(self._operations, demo_session_id)

    # Counts a reported position.
    def count_location(self, rider: Actor) -> None:
        """Count one position. A rider normally sends one every five seconds.

        Args:
            rider: The authenticated rider, with or without a demonstration.

        Raises:
            TooManyRequestsError: If there were too many.
        """
        if rider.demo_session_id is not None:
            self._take(self._locations, rider.id)

    # Counts an attempt to accept an offer.
    def count_acceptance(self, rider: Actor) -> None:
        """Count one acceptance. Each one locks an order in the database.

        Args:
            rider: The authenticated rider, with or without a demonstration.

        Raises:
            TooManyRequestsError: If there were too many.
        """
        if rider.demo_session_id is not None:
            self._take(self._acceptances, rider.id)

    # Takes a coin.
    @staticmethod
    def _take(limiter: RateLimiter, key: uuid.UUID) -> None:
        """Take one coin, or report how long to wait for the next one.

        Args:
            limiter: Limiter for this kind of request.
            key: Whose bucket it is.
        """
        wait_seconds = limiter.take(key)
        if wait_seconds:
            raise TooManyRequestsError(
                "Too many requests. Please wait a moment.", wait_seconds
            )
