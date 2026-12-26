"""Tests of rules that must hold when transactions run at the same time."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from sqlalchemy import Executable, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.db.base import Base
from app.models import RiderOffer
from app.models.enums import OfferStatus
from tests.integration.database import violated_constraint, wait_until_blocked
from tests.integration.factories import (
    make_customer,
    make_offer,
    make_order,
    make_restaurant,
)

pytestmark = pytest.mark.integration

COMPETITORS = 10


# Saves test data so that other transactions can see it.
async def commit_all(engine: AsyncEngine, instances: Sequence[Base]) -> None:
    """Save objects permanently in the temporary database.

    Args:
        engine: Engine connected to the test database.
        instances: Objects to save.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add_all(instances)
        await session.commit()


# Builds the statement a rider's acceptance will eventually run.
def accept_offer(offer: RiderOffer) -> Executable:
    """Return an UPDATE that marks an offer as accepted.

    Args:
        offer: Offer to accept.
    """
    return (
        update(RiderOffer)
        .where(RiderOffer.id == offer.id)
        .values(status=OfferStatus.ACCEPTED, responded_at=datetime.now(UTC))
    )


# Runs competing writes, each in its own transaction, at the same time.
async def race(
    engine: AsyncEngine, competitors: Sequence[Executable | Base]
) -> list[str | None]:
    """Let several transactions compete.

    Args:
        engine: Engine connected to the test database.
        competitors: One statement to run or object to insert per transaction.

    Returns:
        For each competitor, None if it committed, otherwise the name of the
        constraint that stopped it.
    """
    starting_line = asyncio.Barrier(len(competitors))

    # Performs the work of one competitor.
    async def compete(competitor: Executable | Base) -> str | None:
        """Write in a separate transaction once every competitor is ready.

        Args:
            competitor: Statement to run or object to insert.

        Returns:
            None on success, otherwise the violated constraint.
        """
        async with AsyncSession(engine) as session:
            # Connect first, so all writes start as close together as possible.
            await session.execute(text("SELECT 1"))
            await starting_line.wait()
            try:
                if isinstance(competitor, Base):
                    session.add(competitor)
                else:
                    await session.execute(competitor)
                await session.commit()
            except IntegrityError as error:
                return violated_constraint(error)
            return None

    return await asyncio.gather(*(compete(item) for item in competitors))


# Checks that one order cannot be won by two riders.
async def test_only_one_rider_wins_an_order(engine: AsyncEngine) -> None:
    """Ten riders accept one order at once and exactly one succeeds."""
    order = make_order()
    offers = [make_offer(order=order) for _ in range(COMPETITORS)]
    await commit_all(engine, offers)

    results = await race(engine, [accept_offer(offer) for offer in offers])

    assert results.count(None) == 1
    assert results.count("uq_rider_offers_order_id_accepted") == COMPETITORS - 1


# Checks that simultaneous retries create one order.
async def test_simultaneous_retries_create_one_order(engine: AsyncEngine) -> None:
    """Ten requests with one idempotency key create exactly one order."""
    restaurant, customer = make_restaurant(), make_customer()
    await commit_all(engine, [restaurant, customer])

    results = await race(
        engine,
        [
            make_order(
                restaurant_id=restaurant.id,
                customer_id=customer.id,
                idempotency_key="same-key",
            )
            for _ in range(COMPETITORS)
        ],
    )

    assert results.count(None) == 1
    assert results.count("uq_orders_customer_id_idempotency_key") == COMPETITORS - 1


# Checks what a second acceptance does while the first is undecided.
@pytest.mark.parametrize(
    ("first_commits", "expected_result"),
    [
        pytest.param(True, "uq_rider_offers_order_id_accepted", id="first-commits"),
        pytest.param(False, None, id="first-rolls-back"),
    ],
)
async def test_second_acceptance_waits_for_the_first(
    engine: AsyncEngine, first_commits: bool, expected_result: str | None
) -> None:
    """The second transaction waits, then fails or succeeds accordingly."""
    order = make_order()
    offers = [make_offer(order=order), make_offer(order=order)]
    await commit_all(engine, offers)

    async with AsyncSession(engine) as first:
        await first.execute(accept_offer(offers[0]))
        second = asyncio.create_task(race(engine, [accept_offer(offers[1])]))
        await wait_until_blocked(engine)
        assert not second.done()

        if first_commits:
            await first.commit()
        else:
            await first.rollback()

    assert await second == [expected_result]
