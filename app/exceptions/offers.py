"""Reasons an acceptance can be rejected."""

from app.exceptions.base import ApplicationError
from app.models.enums import OfferStatus


# Raised when an offer does not exist.
class OfferNotFoundError(ApplicationError):
    """No offer has the requested ID."""

    message = "Offer not found"


# Raised when the offer was made to someone else.
class OfferAccessDeniedError(ApplicationError):
    """The offer belongs to another rider."""

    message = "This offer was made to another rider"


# Raised when the rider was too slow.
class OfferExpiredError(ApplicationError):
    """The deadline of the offer has passed."""

    message = "Offer has expired"


# Raised when the offer ended in another way.
class OfferClosedError(ApplicationError):
    """The offer was cancelled or rejected before."""

    # Names the status, so the rider can see what happened.
    def __init__(self, status: OfferStatus) -> None:
        """Create the error.

        Args:
            status: Status the offer has now.
        """
        super().__init__(f"Offer can no longer be accepted: it is {status}")


# Raised when another rider was faster.
class OrderAlreadyAssignedError(ApplicationError):
    """The order already has a rider."""

    message = "Order was already assigned to a rider"


# Raised when an order does not need a rider in its current state.
class OrderNotDispatchableError(ApplicationError):
    """Nobody is looking for a rider for this order."""

    message = "Order is not waiting for a rider"


# Raised when a rider has sent no location for too long.
class RiderOfflineError(ApplicationError):
    """The rider has no recent location."""

    message = "You are offline. Send your location, then try again"


# Raised when a rider has paused.
class RiderUnavailableError(ApplicationError):
    """The rider is BUSY and does not want new orders."""

    message = "You are marked as busy"


# Raised when a rider carries as many orders as allowed.
class RiderCapacityFullError(ApplicationError):
    """The rider has no free place for another active order."""

    message = "You already have the maximum number of active orders"


# Raised when the same request may succeed a moment later.
class AcceptanceUnavailableError(ApplicationError):
    """A temporary problem prevented a decision, or hid it from us.

    After a lost connection we cannot know whether PostgreSQL still committed.
    Repeating the request is safe and gives the real answer.
    """

    message = "Service temporarily unavailable, please try again"
