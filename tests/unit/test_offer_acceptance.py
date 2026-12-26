"""Tests of the acceptance rules without a database."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import DBAPIError

from app.db.postgres import is_transaction_conflict
from app.exceptions.base import ApplicationError
from app.exceptions.offers import (
    OfferClosedError,
    OfferExpiredError,
    OrderAlreadyAssignedError,
    OrderNotDispatchableError,
)
from app.exceptions.orders import OrderNotPaidError
from app.models import Order, RiderOffer
from app.models.enums import DispatchStatus, OfferStatus, OrderStatus, PaymentStatus
from app.services.offer_acceptance import check_open, is_accepted_before

NOW = datetime(2026, 12, 25, 10, 0, 30, tzinfo=UTC)
RIDER_ID = uuid.uuid4()


# Builds an order that is waiting for an answer.
def make_order(**overrides: object) -> Order:
    """Return an unsaved, paid order with pending offers.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "current_status": OrderStatus.READY,
        "dispatch_status": DispatchStatus.OFFER_PENDING,
        "payment_status": PaymentStatus.SUCCEEDED,
        "rider_id": None,
    }
    return Order(**(values | overrides))


# Builds an offer that has ten seconds left.
def make_offer(**overrides: object) -> RiderOffer:
    """Return an unsaved, pending offer.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "rider_id": RIDER_ID,
        "status": OfferStatus.PENDING,
        "expires_at": NOW + timedelta(seconds=10),
    }
    return RiderOffer(**(values | overrides))


# Checks the exact end of an offer.
def test_an_offer_is_open_until_just_before_its_deadline() -> None:
    """At the deadline itself, time is over, as for the dispatch worker."""
    moment = timedelta(microseconds=1)

    check_open(make_order(), make_offer(expires_at=NOW + moment), NOW)
    for expires_at in (NOW, NOW - moment):
        with pytest.raises(OfferExpiredError):
            check_open(make_order(), make_offer(expires_at=expires_at), NOW)


# Checks every reason for a rejection.
@pytest.mark.parametrize(
    ("order_values", "offer_values", "reason"),
    [
        ({"rider_id": uuid.uuid4()}, {}, OrderAlreadyAssignedError),
        # The rider learns that someone else was faster, not just "cancelled".
        (
            {"rider_id": uuid.uuid4()},
            {"status": OfferStatus.CANCELLED},
            OrderAlreadyAssignedError,
        ),
        ({}, {"status": OfferStatus.EXPIRED}, OfferExpiredError),
        ({}, {"status": OfferStatus.CANCELLED}, OfferClosedError),
        ({}, {"status": OfferStatus.REJECTED}, OfferClosedError),
        # Contradictory data: accepted, but the order has no rider.
        ({}, {"status": OfferStatus.ACCEPTED}, OfferClosedError),
        ({"payment_status": PaymentStatus.PENDING}, {}, OrderNotPaidError),
        ({"current_status": OrderStatus.CANCELLED}, {}, OrderNotDispatchableError),
        ({"current_status": OrderStatus.ACCEPTED}, {}, OrderNotDispatchableError),
        ({"dispatch_status": DispatchStatus.FAILED}, {}, OrderNotDispatchableError),
    ],
)
def test_reasons_against_an_acceptance(
    order_values: dict[str, object],
    offer_values: dict[str, object],
    reason: type[ApplicationError],
) -> None:
    """One wrong value is enough."""
    with pytest.raises(reason):
        check_open(make_order(**order_values), make_offer(**offer_values), NOW)


# Checks what counts as a repetition.
@pytest.mark.parametrize("status", list(OrderStatus))
def test_repetition_needs_the_accepted_offer_and_the_same_rider(
    status: OrderStatus,
) -> None:
    """The status of the order makes no difference."""
    accepted = make_offer(status=OfferStatus.ACCEPTED)
    own_order = make_order(rider_id=RIDER_ID, current_status=status)

    assert is_accepted_before(own_order, accepted)
    assert not is_accepted_before(own_order, make_offer(status=OfferStatus.EXPIRED))
    assert not is_accepted_before(make_order(rider_id=uuid.uuid4()), accepted)


# Checks which database errors are worth another attempt.
def test_only_conflicts_between_transactions_are_repeated() -> None:
    """A refused value would be refused again."""

    # Imitates an error of the database driver.
    class DriverError(Exception):
        """An error with a PostgreSQL code."""

        # Stores the code.
        def __init__(self, code: str) -> None:
            """Create the error.

            Args:
                code: Five characters that name the problem.
            """
            self.sqlstate = code

    answers = {
        code: is_transaction_conflict(DBAPIError("SELECT 1", None, DriverError(code)))
        for code in ("40P01", "40001", "55P03", "23505", "42703")
    }

    assert answers == {
        "40P01": True,
        "40001": True,
        "55P03": True,
        "23505": False,
        "42703": False,
    }
    assert not is_transaction_conflict(TimeoutError())
