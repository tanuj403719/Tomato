"""Tests of the locking protocol for accepting offers.

``accept_offer`` is a short reference version that exists only in this file. It
shows that the design itself works. ``test_offer_acceptance_races.py`` tests the
real service.
"""

import asyncio
from collections import Counter
from collections.abc import Sequence

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.base import Base
from app.models import Order, Rider, RiderOffer
from app.models.enums import DispatchStatus, OfferStatus, OrderStatus
from tests.integration.factories import (
    make_offer,
    make_ready_order,
    make_rider,
)

pytestmark = pytest.mark.integration


# Follows the acceptance protocol inside the caller's transaction.
async def accept_offer(session: AsyncSession, offer: RiderOffer) -> bool:
    """Try to accept an offer without exceeding the rider's capacity.

    Args:
        session: Session with an open transaction.
        offer: Offer the rider wants to accept.

    Returns:
        True if the rider got the order.
    """
    # Everyone locks the order first and the rider second. A fixed sequence
    # means two transactions can never each hold what the other one needs.
    order = await session.scalar(
        select(Order).where(Order.id == offer.order_id).with_for_update()
    )
    rider = await session.scalar(
        select(Rider).where(Rider.id == offer.rider_id).with_for_update()
    )

    # Read only after locking, so the answers cannot change until commit.
    offer_is_open = await session.scalar(
        select(
            (RiderOffer.status == OfferStatus.PENDING)
            & (RiderOffer.expires_at > func.now())
        ).where(RiderOffer.id == offer.id)
    )
    active_orders = await session.scalar(
        select(func.count())
        .select_from(Order)
        .where(
            Order.rider_id == rider.id,
            Order.current_status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]),
        )
    )
    if (
        not offer_is_open
        or order.current_status is not OrderStatus.READY
        or order.rider_id is not None
        or active_orders >= rider.capacity
    ):
        return False

    await session.execute(
        update(RiderOffer)
        .where(RiderOffer.id == offer.id)
        .values(status=OfferStatus.ACCEPTED, responded_at=func.now())
    )
    order.rider_id = rider.id
    order.dispatch_status = DispatchStatus.ASSIGNED
    await session.execute(
        update(RiderOffer)
        .where(
            RiderOffer.order_id == order.id, RiderOffer.status == OfferStatus.PENDING
        )
        .values(status=OfferStatus.CANCELLED)
    )
    return True


# Accepts many offers at the same moment.
async def accept_simultaneously(
    engine: AsyncEngine, offers: Sequence[RiderOffer]
) -> list[bool]:
    """Save the offers, then accept each in its own transaction at once.

    Args:
        engine: Engine connected to the test database.
        offers: Unsaved offers.

    Returns:
        For each offer, whether it was accepted.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all(offers)
        await session.commit()
    starting_line = asyncio.Barrier(len(offers))

    # Accepts one offer once every transaction is connected.
    async def compete(offer: RiderOffer) -> bool:
        """Run the protocol in a separate transaction.

        Args:
            offer: Offer to accept.

        Returns:
            Whether it was accepted.
        """
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(text("SELECT 1"))
            await starting_line.wait()
            return await accept_offer(session, offer)

    # A deadlock would raise an error here, and a hang would time out.
    async with asyncio.timeout(20):
        return await asyncio.gather(*(compete(offer) for offer in offers))


# Reads the current rows of one table that belong to a test.
async def reload(engine: AsyncEngine, model: type[Base], ids: Sequence) -> list:
    """Load rows in a new session, as another request would see them.

    Args:
        engine: Engine connected to the test database.
        model: Model to load.
        ids: Primary keys to load.
    """
    async with AsyncSession(engine) as session:
        return list(await session.scalars(select(model).where(model.id.in_(ids))))


# Checks that the limit holds for one very fast rider.
@pytest.mark.parametrize("capacity", [1, 2, 3])
async def test_rider_never_exceeds_capacity(engine: AsyncEngine, capacity: int) -> None:
    """Six simultaneous acceptances succeed only up to the capacity."""
    rider = make_rider(capacity=capacity)
    offers = [make_offer(order=make_ready_order(), rider=rider) for _ in range(6)]

    results = await accept_simultaneously(engine, offers)

    assert results.count(True) == capacity
    orders = await reload(engine, Order, [offer.order_id for offer in offers])
    assert [order.rider_id for order in orders].count(rider.id) == capacity


# Checks parallel dispatch: several riders are offered one order.
async def test_parallel_offers_have_one_winner(engine: AsyncEngine) -> None:
    """The first acceptance wins and the other two offers are cancelled."""
    order = make_ready_order()
    offers = [make_offer(order=order) for _ in range(3)]

    results = await accept_simultaneously(engine, offers)

    assert results.count(True) == 1
    saved = await reload(engine, RiderOffer, [offer.id for offer in offers])
    assert Counter(offer.status for offer in saved) == {
        OfferStatus.ACCEPTED: 1,
        OfferStatus.CANCELLED: 2,
    }
    winner = offers[results.index(True)].rider_id
    [saved_order] = await reload(engine, Order, [order.id])
    assert saved_order.rider_id == winner
    assert saved_order.dispatch_status is DispatchStatus.ASSIGNED


# Checks many riders and many orders at once.
async def test_competing_riders_and_orders_do_not_deadlock(
    engine: AsyncEngine,
) -> None:
    """Three riders race for the same four orders and all rules still hold."""
    riders = [make_rider(capacity=2) for _ in range(3)]
    orders = [make_ready_order() for _ in range(4)]
    offers = [make_offer(order=o, rider=r) for o in orders for r in riders]

    results = await accept_simultaneously(engine, offers)

    won = [offer for offer, accepted in zip(offers, results, strict=True) if accepted]
    assert max(Counter(offer.order_id for offer in won).values()) == 1
    assert max(Counter(offer.rider_id for offer in won).values()) <= 2
