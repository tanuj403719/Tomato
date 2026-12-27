"""Reasons an order request can be rejected."""

from app.exceptions.base import ApplicationError
from app.models.enums import OrderStatus


# Raised when an order is placed at a restaurant that does not exist.
class RestaurantNotFoundError(ApplicationError):
    """No restaurant has the requested ID."""

    message = "Restaurant not found"


# Raised when an order does not exist.
class OrderNotFoundError(ApplicationError):
    """No order has the requested ID."""

    message = "Order not found"


# Raised when the order belongs to someone else.
class OrderAccessDeniedError(ApplicationError):
    """The caller is not the order's customer, restaurant or rider."""

    message = "You do not have access to this order"


# Raised when an idempotency key was already used for something else.
class IdempotencyConflictError(ApplicationError):
    """An idempotency key was reused with a different request."""

    message = "Idempotency-Key was already used with a different request"


# Raised when the bookmark for the next page is unusable.
class InvalidCursorError(ApplicationError):
    """The cursor of a list request was not issued by us."""

    message = "Invalid cursor"


# Raised when an order cannot go from its current status to the requested one.
class InvalidStatusTransitionError(ApplicationError):
    """The requested status does not follow the current one."""

    # Names both statuses, so the caller can see what went wrong.
    def __init__(self, current: OrderStatus, requested: OrderStatus) -> None:
        """Create the error.

        Args:
            current: Status the order has now.
            requested: Status that was asked for.
        """
        super().__init__(f"Order cannot change from {current} to {requested}")


# Raised when an unpaid order should move on.
class OrderNotPaidError(ApplicationError):
    """Payment has not succeeded, so the restaurant has nothing to decide yet."""

    message = "Order has not been paid"


# Raised when a restaurant decides too late.
class AcceptanceExpiredError(ApplicationError):
    """The deadline for accepting or rejecting the order has passed."""

    message = "The time to accept this order is over"
