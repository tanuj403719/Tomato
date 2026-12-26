"""Tests of the order state machine, without HTTP or a database."""

from itertools import product

import pytest

from app.core.security import ActorRole
from app.exceptions.auth import PermissionDeniedError
from app.exceptions.orders import InvalidStatusTransitionError, OrderNotPaidError
from app.models.enums import OrderStatus
from app.services.order_status import check_transition

# Written out here instead of imported, so a mistake in the rules is noticed.
LIFECYCLE = [
    ("PLACED", "ACCEPTED", "RESTAURANT"),
    ("ACCEPTED", "READY", "RESTAURANT"),
    ("READY", "PICKED_UP", "RIDER"),
    ("PICKED_UP", "DELIVERED", "RIDER"),
]
STEPS = {(current, requested) for current, requested, _ in LIFECYCLE}
ROLE_FOR = {requested: role for _, requested, role in LIFECYCLE}


# Checks each step of the normal lifecycle.
@pytest.mark.parametrize(("current", "requested", "role"), LIFECYCLE)
def test_lifecycle_steps_are_allowed(current: str, requested: str, role: str) -> None:
    """Every step works for the role it belongs to."""
    assert check_transition(
        ActorRole(role), OrderStatus(current), OrderStatus(requested), is_paid=True
    )


# Checks every pair of statuses that is not a step.
@pytest.mark.parametrize(
    ("current", "requested"),
    [
        pair
        for pair in product(OrderStatus, OrderStatus)
        if pair not in STEPS and not (pair[0] == pair[1] and pair[1] in ROLE_FOR)
    ],
)
def test_all_other_changes_are_refused(
    current: OrderStatus, requested: OrderStatus
) -> None:
    """Skipping, going back and leaving a final status are impossible."""
    role = ActorRole(ROLE_FOR.get(requested, "RESTAURANT"))

    with pytest.raises(InvalidStatusTransitionError) as caught:
        check_transition(role, current, requested, is_paid=True)

    assert caught.value.message == (
        f"Order cannot change from {current.value} to {requested.value}"
    )


# Checks that asking twice is harmless.
@pytest.mark.parametrize(("requested", "role"), ROLE_FOR.items())
def test_current_status_needs_no_change(requested: str, role: str) -> None:
    """The right role gets False instead of an error."""
    status = OrderStatus(requested)

    assert check_transition(ActorRole(role), status, status, is_paid=True) is False


# Checks the permission for each step, also when it is repeated.
@pytest.mark.parametrize("is_repeated", [False, True])
@pytest.mark.parametrize(
    ("current", "requested", "role"),
    [
        (current, requested, role)
        for current, requested, owner in LIFECYCLE
        for role in ActorRole
        if role != owner
    ],
)
def test_other_roles_are_refused(
    current: str, requested: str, role: ActorRole, is_repeated: bool
) -> None:
    """Neither a first nor a repeated request works for another role."""
    with pytest.raises(PermissionDeniedError):
        check_transition(
            role,
            OrderStatus(requested if is_repeated else current),
            OrderStatus(requested),
            is_paid=True,
        )


# Checks that no food is prepared without payment.
@pytest.mark.parametrize(("current", "requested", "role"), LIFECYCLE)
def test_unpaid_orders_cannot_progress(current: str, requested: str, role: str) -> None:
    """Every step requires a successful payment."""
    with pytest.raises(OrderNotPaidError):
        check_transition(
            ActorRole(role), OrderStatus(current), OrderStatus(requested), is_paid=False
        )
