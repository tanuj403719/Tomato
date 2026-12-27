"""Tests of the tables, their defaults and their constraints."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.db.base import Base
from app.models import Order, OrderStatusHistory, OutboxEvent, PaymentEvent
from app.models.enums import (
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    RiderAvailability,
)
from tests.integration.database import violated_constraint
from tests.integration.factories import (
    cancelled_and_refunded,
    make_assigned_order,
    make_customer,
    make_offer,
    make_order,
    make_ready_order,
    make_restaurant,
    make_rider,
)

pytestmark = pytest.mark.integration


# Saves an object and reports which constraint refused it.
async def save_and_get_violation(session: AsyncSession, instance: Base) -> str | None:
    """Expect PostgreSQL to reject an object.

    Args:
        session: Session to save with.
        instance: Invalid object.

    Returns:
        Name of the violated constraint.
    """
    session.add(instance)
    with pytest.raises(IntegrityError) as error:
        await session.flush()
    return violated_constraint(error.value)


# Checks that a restaurant can be saved.
async def test_restaurant_creation(session: AsyncSession) -> None:
    """A restaurant receives an ID and UTC timestamps."""
    restaurant = make_restaurant()
    session.add(restaurant)
    await session.flush()

    assert isinstance(restaurant.id, uuid.UUID)
    assert restaurant.created_at.utcoffset() == timedelta(0)
    assert restaurant.updated_at == restaurant.created_at


# Checks that a customer can be saved.
async def test_customer_creation(session: AsyncSession) -> None:
    """A customer receives an ID and timestamps."""
    customer = make_customer()
    session.add(customer)
    await session.flush()

    assert isinstance(customer.id, uuid.UUID)
    assert customer.created_at is not None


# Checks that a rider can be saved and starts offline.
async def test_rider_creation_defaults_to_offline(session: AsyncSession) -> None:
    """A new rider is OFFLINE and may carry three orders once online."""
    rider = make_rider()
    session.add(rider)
    await session.flush()

    assert rider.availability_status is RiderAvailability.OFFLINE
    assert rider.capacity == 3


# Checks which capacities can be stored.
@pytest.mark.parametrize("capacity", [1, 2, 3])
async def test_valid_capacities_are_accepted(
    session: AsyncSession, capacity: int
) -> None:
    """A rider can be limited to one, two or three orders."""
    session.add(make_rider(capacity=capacity))
    await session.flush()


# Checks that other capacities are refused.
@pytest.mark.parametrize("capacity", [-1, 0, 4])
async def test_invalid_capacities_are_rejected(
    session: AsyncSession, capacity: int
) -> None:
    """Capacities outside 1 to 3 violate the CHECK constraint."""
    violation = await save_and_get_violation(session, make_rider(capacity=capacity))

    assert violation == "ck_riders_capacity_range"


# Checks that an order does not need a rider at first.
async def test_order_creation_without_rider(session: AsyncSession) -> None:
    """A new order is PLACED, unpaid and has no rider."""
    order = make_order()
    session.add(order)
    await session.flush()

    assert order.rider_id is None
    assert order.current_status is OrderStatus.PLACED
    assert order.dispatch_status is DispatchStatus.NOT_STARTED
    assert order.payment_status is PaymentStatus.PENDING
    assert order.paid_at is None
    assert order.created_at is not None


# Checks that an offer can be saved and starts pending.
async def test_offer_creation_defaults_to_pending(session: AsyncSession) -> None:
    """A new offer is PENDING, unanswered and has a start time."""
    offer = make_offer()
    session.add(offer)
    await session.flush()

    assert offer.status is OfferStatus.PENDING
    assert offer.offered_at is not None
    assert offer.responded_at is None


# Checks that history can be saved and read in the right order.
async def test_history_is_chronological_within_a_transaction(
    session: AsyncSession,
) -> None:
    """Two changes in one transaction keep different, increasing times."""
    order = make_order()
    session.add(order)
    changes = [
        (None, OrderStatus.PLACED),
        (OrderStatus.PLACED, OrderStatus.ACCEPTED),
    ]
    for previous, new in changes:
        session.add(
            OrderStatusHistory(order=order, previous_status=previous, new_status=new)
        )
        await session.flush()

    # populate_existing reads the rows again instead of using cached objects.
    loaded = await session.scalar(
        select(Order)
        .where(Order.id == order.id)
        .options(selectinload(Order.status_history))
        .execution_options(populate_existing=True)
    )

    history = loaded.status_history
    assert [(h.previous_status, h.new_status) for h in history] == changes
    assert history[0].changed_at < history[1].changed_at


# Checks that an outbox event can be saved and found.
async def test_outbox_event_creation(session: AsyncSession) -> None:
    """A new event is unpublished, has no attempts and keeps its payload."""
    order = make_order()
    payload = {"order_id": "example", "nested": {"values": [1, 2]}}
    event = OutboxEvent(
        order=order, event_type="ORDER_READY_FOR_DISPATCH", payload=payload
    )
    session.add(event)
    await session.flush()

    unpublished = await session.scalar(
        select(OutboxEvent)
        .where(OutboxEvent.published_at.is_(None), OutboxEvent.order_id == order.id)
        .execution_options(populate_existing=True)
    )

    assert unpublished is event
    assert unpublished.attempt_count == 0
    assert unpublished.payload == payload


# Checks coordinate limits on restaurants.
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"latitude": 90.1}, "ck_restaurants_latitude_range"),
        ({"latitude": -90.1}, "ck_restaurants_latitude_range"),
        ({"latitude": float("nan")}, "ck_restaurants_latitude_range"),
        ({"longitude": 180.1}, "ck_restaurants_longitude_range"),
        ({"longitude": -180.1}, "ck_restaurants_longitude_range"),
    ],
)
async def test_invalid_restaurant_coordinates_are_rejected(
    session: AsyncSession, overrides: dict[str, float], constraint: str
) -> None:
    """Coordinates outside the globe, or not a number, are refused."""
    violation = await save_and_get_violation(session, make_restaurant(**overrides))

    assert violation == constraint


# Checks that the limits themselves are valid.
@pytest.mark.parametrize(("latitude", "longitude"), [(90, 180), (-90, -180)])
async def test_boundary_coordinates_are_accepted(
    session: AsyncSession, latitude: float, longitude: float
) -> None:
    """The poles and the 180th meridian are real places."""
    session.add(make_restaurant(latitude=latitude, longitude=longitude))
    await session.flush()


# Checks every rule on the orders table.
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"delivery_latitude": 91}, "ck_orders_delivery_latitude_range"),
        ({"delivery_longitude": -181}, "ck_orders_delivery_longitude_range"),
        ({"request_fingerprint": "too-short"}, "ck_orders_request_fingerprint_sha256"),
        ({"restaurant_id": uuid.uuid4()}, "fk_orders_restaurant_id_restaurants"),
        ({"customer_id": uuid.uuid4()}, "fk_orders_customer_id_customers"),
        ({"total_amount": Decimal("-0.01")}, "ck_orders_total_amount_range"),
        ({"total_amount": Decimal("NaN")}, "ck_orders_total_amount_range"),
        (
            {"payment_status": PaymentStatus.SUCCEEDED},
            "ck_orders_paid_at_matches_payment_status",
        ),
        (
            {"paid_at": datetime(2030, 1, 1, tzinfo=UTC)},
            "ck_orders_paid_at_matches_payment_status",
        ),
    ],
)
async def test_invalid_orders_are_rejected(
    session: AsyncSession, overrides: dict[str, Any], constraint: str
) -> None:
    """Bad coordinates, unknown references and impossible states are refused."""
    violation = await save_and_get_violation(session, make_order(**overrides))

    assert violation == constraint


# Checks that an order cannot be assigned to an unknown rider.
async def test_unknown_rider_is_rejected(session: AsyncSession) -> None:
    """An assigned order must refer to a rider that exists."""
    order = make_ready_order(
        dispatch_status=DispatchStatus.ASSIGNED, rider_id=uuid.uuid4()
    )

    violation = await save_and_get_violation(session, order)

    assert violation == "fk_orders_rider_id_riders"


# Checks that the kitchen cannot start before payment.
@pytest.mark.parametrize(
    ("current_status", "dispatch_status"),
    [
        (OrderStatus.ACCEPTED, DispatchStatus.NOT_STARTED),
        (OrderStatus.READY, DispatchStatus.NOT_STARTED),
        (OrderStatus.PICKED_UP, DispatchStatus.ASSIGNED),
        (OrderStatus.DELIVERED, DispatchStatus.COMPLETED),
    ],
)
async def test_unpaid_orders_cannot_progress(
    session: AsyncSession, current_status: OrderStatus, dispatch_status: DispatchStatus
) -> None:
    """Every status from ACCEPTED onwards requires successful payment."""
    # Follow the rider rules, so that payment is the only rule left to break.
    is_assigned = dispatch_status is not DispatchStatus.NOT_STARTED
    order = make_order(
        rider=make_rider() if is_assigned else None,
        current_status=current_status,
        dispatch_status=dispatch_status,
    )

    violation = await save_and_get_violation(session, order)

    assert violation == "ck_orders_paid_before_acceptance"


# Builds a paid order in any state.
def make_paid_order(
    current_status: str, dispatch_status: str, has_rider: bool
) -> Order:
    """Return an unsaved, paid order. If it is cancelled, the money went back.

    Args:
        current_status: Status of the order.
        dispatch_status: Status of the search for a rider.
        has_rider: Whether a rider is assigned.
    """
    status = OrderStatus(current_status)
    values = {"current_status": status}
    if status is OrderStatus.CANCELLED:
        values = cancelled_and_refunded()
    return make_ready_order(
        **values,
        dispatch_status=DispatchStatus(dispatch_status),
        rider=make_rider() if has_rider else None,
    )


# Checks combinations of order status, dispatch status and rider that are wrong.
@pytest.mark.parametrize(
    ("current_status", "dispatch_status", "has_rider", "constraint"),
    [
        ("PLACED", "SEARCHING", False, "ck_orders_dispatch_matches_current_status"),
        ("ACCEPTED", "ASSIGNED", True, "ck_orders_dispatch_matches_current_status"),
        ("READY", "COMPLETED", True, "ck_orders_dispatch_matches_current_status"),
        ("PICKED_UP", "SEARCHING", True, "ck_orders_dispatch_matches_current_status"),
        ("DELIVERED", "ASSIGNED", True, "ck_orders_dispatch_matches_current_status"),
        ("READY", "ASSIGNED", False, "ck_orders_rider_present_when_assigned"),
        ("PICKED_UP", "ASSIGNED", False, "ck_orders_rider_present_when_assigned"),
        ("DELIVERED", "COMPLETED", False, "ck_orders_rider_present_when_assigned"),
        ("PLACED", "NOT_STARTED", True, "ck_orders_rider_absent_until_assigned"),
        ("ACCEPTED", "NOT_STARTED", True, "ck_orders_rider_absent_until_assigned"),
        ("READY", "NOT_STARTED", True, "ck_orders_rider_absent_until_assigned"),
        ("READY", "SEARCHING", True, "ck_orders_rider_absent_until_assigned"),
        ("READY", "OFFER_PENDING", True, "ck_orders_rider_absent_until_assigned"),
        ("READY", "FAILED", True, "ck_orders_rider_absent_until_assigned"),
        ("CANCELLED", "NOT_STARTED", True, "ck_orders_rider_absent_until_assigned"),
    ],
)
async def test_impossible_dispatch_states_are_rejected(
    session: AsyncSession,
    current_status: str,
    dispatch_status: str,
    has_rider: bool,
    constraint: str,
) -> None:
    """The two statuses and the rider must never contradict each other."""
    order = make_paid_order(current_status, dispatch_status, has_rider)

    assert await save_and_get_violation(session, order) == constraint


# Checks that the rules do not block legitimate states.
@pytest.mark.parametrize(
    ("current_status", "dispatch_status", "has_rider"),
    [
        ("PLACED", "NOT_STARTED", False),
        ("ACCEPTED", "NOT_STARTED", False),
        ("READY", "NOT_STARTED", False),
        ("READY", "SEARCHING", False),
        ("READY", "OFFER_PENDING", False),
        ("READY", "FAILED", False),
        ("READY", "ASSIGNED", True),
        ("PICKED_UP", "ASSIGNED", True),
        ("DELIVERED", "COMPLETED", True),
        ("CANCELLED", "NOT_STARTED", False),
        ("CANCELLED", "CANCELLED", False),
        ("CANCELLED", "CANCELLED", True),
        ("CANCELLED", "ASSIGNED", True),
    ],
)
async def test_valid_paid_states_are_accepted(
    session: AsyncSession, current_status: str, dispatch_status: str, has_rider: bool
) -> None:
    """A paid order can be in every state of the intended lifecycle."""
    session.add(make_paid_order(current_status, dispatch_status, has_rider))
    await session.flush()


# Checks that an order can be cancelled before it was paid.
async def test_unpaid_order_can_be_cancelled(session: AsyncSession) -> None:
    """Cancelling does not require payment."""
    session.add(make_order(current_status=OrderStatus.CANCELLED))
    await session.flush()


# Checks the rules on payment events.
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"amount": Decimal(-1)}, "ck_payment_events_amount_range"),
        (
            {"request_fingerprint": "short"},
            "ck_payment_events_request_fingerprint_sha256",
        ),
        ({"order_id": uuid.uuid4()}, "fk_payment_events_order_id_orders"),
        (
            {"external_event_id": "event-1"},
            "uq_payment_events_external_event_id",
        ),
    ],
)
async def test_invalid_payment_events_are_rejected(
    session: AsyncSession, overrides: dict[str, Any], constraint: str
) -> None:
    """Bad amounts, unknown orders and repeated event IDs are refused."""
    order = make_order()
    session.add(order)
    await session.flush()
    values = {
        "external_event_id": "event-1",
        "order_id": order.id,
        "event_type": "payment.succeeded",
        "amount": Decimal(500),
        "request_fingerprint": "a" * 64,
    }
    session.add(PaymentEvent(**values))
    await session.flush()

    second = PaymentEvent(**(values | {"external_event_id": "event-2"} | overrides))

    assert await save_and_get_violation(session, second) == constraint


# Checks every rule on the rider_offers table.
@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        (
            {"expires_at": datetime(2020, 1, 1, tzinfo=UTC)},
            "ck_rider_offers_expires_after_offered",
        ),
        (
            {"status": OfferStatus.ACCEPTED},
            "ck_rider_offers_responded_at_matches_status",
        ),
        (
            {"responded_at": datetime(2030, 1, 1, tzinfo=UTC)},
            "ck_rider_offers_responded_at_matches_status",
        ),
    ],
)
async def test_invalid_offers_are_rejected(
    session: AsyncSession, overrides: dict[str, Any], constraint: str
) -> None:
    """Expired-at-birth offers and inconsistent answers are refused."""
    violation = await save_and_get_violation(session, make_offer(**overrides))

    assert violation == constraint


# Checks the rules on history and outbox rows.
async def test_invalid_history_and_events_are_rejected(session: AsyncSession) -> None:
    """A change to the same status and a negative count are refused."""
    order = make_order()
    session.add(order)
    await session.flush()
    invalid_rows = {
        "ck_order_status_history_status_changed": OrderStatusHistory(
            order_id=order.id,
            previous_status=OrderStatus.PLACED,
            new_status=OrderStatus.PLACED,
        ),
        "ck_outbox_events_attempt_count_not_negative": OutboxEvent(
            order_id=order.id, event_type="example", payload={}, attempt_count=-1
        ),
    }

    for constraint, row in invalid_rows.items():
        # A savepoint keeps the order usable after each expected failure.
        async with session.begin_nested() as savepoint:
            assert await save_and_get_violation(session, row) == constraint
            await savepoint.rollback()


# Checks that PostgreSQL itself refuses unknown status values.
@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("riders", "availability_status"),
        ("orders", "current_status"),
        ("orders", "dispatch_status"),
        ("orders", "payment_status"),
        ("rider_offers", "status"),
        ("order_status_history", "previous_status"),
        ("order_status_history", "new_status"),
    ],
)
async def test_unknown_status_is_rejected(
    session: AsyncSession, table: str, column: str
) -> None:
    """Raw SQL, which bypasses our Python enums, cannot store a bad status."""
    # A cancelled order may have any dispatch status, so the only rule left to
    # break is the list of allowed values. The same is true for the payment status of
    # an order that was paid once.
    order = make_order(current_status=OrderStatus.CANCELLED)
    if column == "payment_status":
        order = make_ready_order(**cancelled_and_refunded())
    offer = make_offer(order=order)
    history = OrderStatusHistory(
        order=offer.order,
        previous_status=OrderStatus.PLACED,
        new_status=OrderStatus.CANCELLED,
    )
    session.add_all([offer, history])
    await session.flush()
    row = {
        "riders": offer.rider,
        "orders": offer.order,
        "rider_offers": offer,
        "order_status_history": history,
    }[table]

    # Change only this test's row: others may break a different rule first.
    # Table and column names come from the fixed list above, not user input.
    with pytest.raises(IntegrityError) as error:
        await session.execute(
            text(f"UPDATE {table} SET {column} = 'UNKNOWN' WHERE id = :id"),
            {"id": row.id},
        )

    assert violated_constraint(error.value) == f"ck_{table}_{column}"


# Checks that one customer cannot reuse an idempotency key.
async def test_duplicate_idempotency_key_is_rejected(session: AsyncSession) -> None:
    """The same customer and key cannot create a second order."""
    customer = make_customer()
    session.add(make_order(customer=customer, idempotency_key="key-1"))
    await session.flush()

    violation = await save_and_get_violation(
        session, make_order(customer=customer, idempotency_key="key-1")
    )

    assert violation == "uq_orders_customer_id_idempotency_key"


# Checks that keys of different customers are independent.
async def test_customers_can_use_the_same_idempotency_key(
    session: AsyncSession,
) -> None:
    """Two customers who happen to use one key both get their order."""
    session.add(make_order(customer=make_customer(), idempotency_key="key-1"))
    session.add(make_order(customer=make_customer(), idempotency_key="key-1"))
    await session.flush()


# Checks which combinations of offers an order may have.
async def test_order_offers_to_many_riders_but_one_accepts(
    session: AsyncSession,
) -> None:
    """Several riders can hold offers, but a second acceptance is refused."""
    order = make_order()
    now = datetime.now(UTC)
    session.add_all([make_offer(order=order) for _ in range(3)])
    session.add(make_offer(order=order, status=OfferStatus.ACCEPTED, responded_at=now))
    await session.flush()

    violation = await save_and_get_violation(
        session,
        make_offer(order=order, status=OfferStatus.ACCEPTED, responded_at=now),
    )

    assert violation == "uq_rider_offers_order_id_accepted"


# Checks repeated offers to the same rider.
async def test_rider_can_be_offered_again_only_after_expiry(
    session: AsyncSession,
) -> None:
    """A duplicate pending offer is refused, but a later retry is allowed."""
    order, rider = make_order(), make_rider()
    first = make_offer(order=order, rider=rider)
    session.add(first)
    await session.flush()
    first.status = OfferStatus.EXPIRED
    await session.flush()
    session.add(make_offer(order=order, rider=rider))
    await session.flush()

    violation = await save_and_get_violation(
        session, make_offer(order=order, rider=rider)
    )

    assert violation == "uq_rider_offers_order_id_rider_id_pending"


# Checks sequential dispatch: one rider after another.
async def test_order_can_be_offered_to_next_rider(session: AsyncSession) -> None:
    """After an expired and a rejected offer, a third rider can accept."""
    order, now = make_ready_order(), datetime.now(UTC)
    session.add_all(
        [
            make_offer(order=order, status=OfferStatus.EXPIRED),
            make_offer(order=order, status=OfferStatus.REJECTED, responded_at=now),
            make_offer(order=order, status=OfferStatus.ACCEPTED, responded_at=now),
        ]
    )
    await session.flush()


# Checks that the old limit of one active order is gone.
async def test_rider_can_have_several_active_orders(session: AsyncSession) -> None:
    """One rider can hold three assigned orders at the same time."""
    rider = make_rider(capacity=3)
    session.add_all([make_assigned_order(rider=rider) for _ in range(3)])
    await session.flush()


# Checks that deleting an order cannot erase its history.
async def test_order_with_history_cannot_be_deleted(session: AsyncSession) -> None:
    """PostgreSQL refuses the deletion instead of cascading it."""
    order = make_order()
    session.add(OrderStatusHistory(order=order, new_status=OrderStatus.PLACED))
    await session.flush()

    await session.delete(order)
    with pytest.raises(IntegrityError) as error:
        await session.flush()

    assert violated_constraint(error.value) == "fk_order_status_history_order_id_orders"


# Checks that updates refresh updated_at without a hidden query.
async def test_updated_at_changes_and_is_readable(engine: AsyncEngine) -> None:
    """updated_at moves forward and can be read safely in async code."""
    # Two real transactions are needed, because now() is constant within one.
    async with AsyncSession(engine, expire_on_commit=False) as session:
        rider = make_rider()
        session.add(rider)
        await session.commit()
        rider.availability_status = RiderAvailability.AVAILABLE
        await session.commit()

        assert rider.updated_at > rider.created_at


# Checks that related rows are only loaded on purpose.
async def test_lazy_loading_is_refused(session: AsyncSession) -> None:
    """Reading an unloaded relationship raises a clear error."""
    order = make_order()
    session.add(order)
    await session.flush()
    order_id = order.id
    session.expunge_all()

    loaded = await session.get_one(Order, order_id)

    with pytest.raises(InvalidRequestError, match="lazy='raise'"):
        _ = loaded.restaurant
