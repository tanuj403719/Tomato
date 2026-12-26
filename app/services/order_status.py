"""The state machine of an order: which status may follow which, and who decides.

Nothing here uses HTTP or the database, so every rule can be read in one place and
tested without either.
"""

from dataclasses import dataclass

from app.core.security import ActorRole
from app.exceptions.auth import PermissionDeniedError
from app.exceptions.orders import InvalidStatusTransitionError, OrderNotPaidError
from app.models.enums import OrderStatus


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
# creating an order leads there. CANCELLED is missing because nobody has decided
# yet who may cancel, until when, and what happens to the money.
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
