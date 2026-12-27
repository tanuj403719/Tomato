"""The state machine of an order: which status may follow which, and who decides.

Nothing here uses HTTP or the database, so every rule can be read in one place and
tested without either.
"""

from dataclasses import dataclass

from app.core.security import ActorRole
from app.exceptions.auth import PermissionDeniedError
from app.exceptions.orders import (
    AcceptanceExpiredError,
    InvalidStatusTransitionError,
    OrderNotPaidError,
)
from app.models.enums import CancellationReason, OrderStatus


# Describes the one way to reach a status.
@dataclass(frozen=True)
class TransitionRule:
    """Condition for entering a status.

    Attributes:
        previous: Status the order must have before.
        role: Role that may request the change.
    """

    previous: OrderStatus
    role: ActorRole


# The complete lifecycle, by requested status. PLACED is missing because only
# creating an order leads there. CANCELLED is missing because nobody can simply ask for
# it. Rejecting needs a reason and causes a refund, so it is a request of its own, see
# ``check_rejection``. The other way to CANCELLED is the deadline of the restaurant.
TRANSITION_RULES = {
    OrderStatus.ACCEPTED: TransitionRule(OrderStatus.PLACED, ActorRole.RESTAURANT),
    OrderStatus.READY: TransitionRule(OrderStatus.ACCEPTED, ActorRole.RESTAURANT),
    OrderStatus.PICKED_UP: TransitionRule(OrderStatus.READY, ActorRole.RIDER),
    OrderStatus.DELIVERED: TransitionRule(OrderStatus.PICKED_UP, ActorRole.RIDER),
}


# Decides about one requested status change.
def check_transition(
    role: ActorRole, current: OrderStatus, requested: OrderStatus, is_paid: bool
) -> bool:
    """Check a request against the lifecycle.

    The caller must already have checked that the actor belongs to the order. A
    role alone does not say whose restaurant or rider it is.

    Args:
        role: Role of the actor.
        current: Status the order has now.
        requested: Status the actor wants.
        is_paid: Whether payment has succeeded.

    Returns:
        True if the status must change, False if the order already has it.

    Raises:
        InvalidStatusTransitionError: If the order cannot take this step.
        PermissionDeniedError: If the step belongs to another role.
        OrderNotPaidError: If the order must be paid for first.
    """
    rule = TRANSITION_RULES.get(requested)
    if rule is None:
        raise InvalidStatusTransitionError(current, requested)
    # Before the comparison with the current status, so that repeating a request
    # is no way around the permission.
    if role is not rule.role:
        raise PermissionDeniedError
    if current is requested:
        return False
    if current is not rule.previous:
        raise InvalidStatusTransitionError(current, requested)
    if not is_paid:
        raise OrderNotPaidError
    return True


# Decides about a request to reject an order.
def check_rejection(
    role: ActorRole,
    current: OrderStatus,
    cancellation_reason: CancellationReason | None,
    is_paid: bool,
) -> bool:
    """Check whether a restaurant may still say no.

    That is possible only between the payment and the acceptance. Without a payment, the
    restaurant has nothing to decide yet. After the acceptance, the customer relies on
    it.

    The caller must already have checked that the order belongs to the restaurant.

    Args:
        role: Role of the actor.
        current: Status the order has now.
        cancellation_reason: Why it was cancelled, if it was.
        is_paid: Whether the customer has paid at some time.

    Returns:
        True if the order must be cancelled, False if the restaurant rejected it before.

    Raises:
        PermissionDeniedError: If the actor is not a restaurant.
        AcceptanceExpiredError: If the deadline has already cancelled the order.
        InvalidStatusTransitionError: If the order was accepted before.
        OrderNotPaidError: If the order has not been paid.
    """
    if role is not ActorRole.RESTAURANT:
        raise PermissionDeniedError
    if cancellation_reason is CancellationReason.RESTAURANT_REJECTED:
        return False
    if cancellation_reason is CancellationReason.RESTAURANT_ACCEPTANCE_TIMEOUT:
        raise AcceptanceExpiredError
    if current is not OrderStatus.PLACED:
        raise InvalidStatusTransitionError(current, OrderStatus.CANCELLED)
    if not is_paid:
        raise OrderNotPaidError
    return True
