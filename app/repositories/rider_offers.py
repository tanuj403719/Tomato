"""Database operations on offers to riders."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import bindparam, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.models import Order, RiderOffer
from app.models.enums import OfferStatus, OrderStatus

# What makes an offer acceptable. The time is compared as well: an overdue offer is
# still stored as PENDING until a worker gets to it.
_IS_OPEN = (
    RiderOffer.status == OfferStatus.PENDING,
    RiderOffer.expires_at > func.now(),
    # The order may have been cancelled or given to someone else.
    Order.current_status == OrderStatus.READY,
    Order.rider_id.is_(None),
)

# Offers that a rider can accept, with order and restaurant.
#
# By far the most frequent query: every rider asks every few seconds. Building it
# once instead of each time saves about a third of the time that Python needs for it.
_ACTIVE_OFFERS = (
    select(RiderOffer)
    .join(RiderOffer.order)
    .where(RiderOffer.rider_id == bindparam("rider_id"), *_IS_OPEN)
    .order_by(RiderOffer.expires_at, RiderOffer.id)
    .options(joinedload(RiderOffer.order).joinedload(Order.restaurant))
)


# Reads and writes offers. It never commits: the service does.
class RiderOfferRepository:
    """Queries for offers. Lock the order before changing its offers."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Ends offers whose time is over.
    async def expire_overdue(
        self, order_id: uuid.UUID, now: datetime
    ) -> Sequence[RiderOffer]:
        """Change overdue pending offers of an order to EXPIRED.

        The rows are kept, because they show who was asked before.

        Args:
            order_id: Order that was locked before.
            now: Current time of PostgreSQL.

        Returns:
            The offers that expired in this call.
        """
        result = await self._session.scalars(
            update(RiderOffer)
            .where(
                RiderOffer.order_id == order_id,
                RiderOffer.status == OfferStatus.PENDING,
                RiderOffer.expires_at <= now,
            )
            .values(status=OfferStatus.EXPIRED)
            .returning(RiderOffer)
        )
        return result.all()

    # Finds out how long riders can still accept.
    async def find_pending_deadline(self, order_id: uuid.UUID) -> datetime | None:
        """Return when the last pending offer of an order ends.

        Call ``expire_overdue`` first, so that only valid offers are pending.

        Args:
            order_id: Order that was locked before.

        Returns:
            The latest deadline, or None if no offer is pending.
        """
        return await self._session.scalar(
            select(func.max(RiderOffer.expires_at)).where(
                RiderOffer.order_id == order_id,
                RiderOffer.status == OfferStatus.PENDING,
            )
        )

    # Lists who was asked before.
    async def find_asked_riders(self, order_id: uuid.UUID) -> dict[uuid.UUID, datetime]:
        """Return every rider who ever had an offer for an order.

        Args:
            order_id: Order to look at.

        Returns:
            For each rider, when their latest offer ended.
        """
        rows = await self._session.execute(
            select(RiderOffer.rider_id, func.max(RiderOffer.expires_at))
            .where(RiderOffer.order_id == order_id)
            .group_by(RiderOffer.rider_id)
        )
        return {rider_id: ended_at for rider_id, ended_at in rows}

    # Offers an order to riders.
    async def add_offers(
        self,
        order_id: uuid.UUID,
        rider_ids: Sequence[uuid.UUID],
        offered_at: datetime,
        expires_at: datetime,
    ) -> list[RiderOffer]:
        """Create one pending offer per rider, all with the same deadline.

        Args:
            order_id: Order that was locked before.
            rider_ids: Riders to ask.
            offered_at: Current time of PostgreSQL.
            expires_at: When the offers end.

        Returns:
            The new offers.
        """
        offers = [
            RiderOffer(
                id=uuid.uuid4(),
                order_id=order_id,
                rider_id=rider_id,
                status=OfferStatus.PENDING,
                offered_at=offered_at,
                expires_at=expires_at,
            )
            for rider_id in rider_ids
        ]
        self._session.add_all(offers)
        await self._session.flush()
        return offers

    # Loads an offer without keeping anyone waiting.
    async def find_offer(self, offer_id: uuid.UUID) -> RiderOffer | None:
        """Load an offer and its order without a lock.

        The result may be outdated a moment later. It says which order has to be
        locked, but it is no basis for assigning a rider.

        Args:
            offer_id: Offer to load.

        Returns:
            The offer, or None if it does not exist.
        """
        return await self._session.get(
            RiderOffer, offer_id, options=[joinedload(RiderOffer.order)]
        )

    # Locks everything that an acceptance can change.
    async def lock_offers(
        self, order_id: uuid.UUID, offer_id: uuid.UUID
    ) -> Sequence[RiderOffer]:
        """Lock one offer and all pending offers of the same order.

        Args:
            order_id: Order that was locked before.
            offer_id: Offer that is included whatever its status is.

        Returns:
            The offers, always in the same sequence.
        """
        result = await self._session.scalars(
            select(RiderOffer)
            .where(
                RiderOffer.order_id == order_id,
                or_(
                    RiderOffer.id == offer_id,
                    RiderOffer.status == OfferStatus.PENDING,
                ),
            )
            .order_by(RiderOffer.id)
            .with_for_update()
        )
        return result.all()

    # Records that a rider said yes.
    async def accept(self, offer: RiderOffer, now: datetime) -> None:
        """Mark an offer as accepted.

        The unique index ``uq_rider_offers_order_id_accepted`` refuses a second
        accepted offer for the same order, even if our own checks were wrong.

        Args:
            offer: Offer that was locked by ``lock_offers``.
            now: Current time of PostgreSQL.
        """
        offer.status = OfferStatus.ACCEPTED
        offer.responded_at = now
        await self._session.flush()

    # Ends the offers of the riders who were not chosen.
    async def close(self, offers: Sequence[RiderOffer], now: datetime) -> None:
        """Cancel pending offers, or expire them if their time was over anyway.

        Args:
            offers: Pending offers that were locked by ``lock_offers``.
            now: Current time of PostgreSQL.
        """
        for offer in offers:
            is_overdue = offer.expires_at <= now
            offer.status = OfferStatus.EXPIRED if is_overdue else OfferStatus.CANCELLED
        await self._session.flush()

    # Lists what a rider can accept.
    async def list_active(self, rider_id: uuid.UUID) -> Sequence[RiderOffer]:
        """Return a rider's valid offers with order and restaurant.

        The time is compared here as well. An overdue offer is still stored as
        PENDING until a worker gets to it.

        Args:
            rider_id: Rider whose offers to load.

        Returns:
            The offers, the one that ends first at the beginning.
        """
        result = await self._session.scalars(_ACTIVE_OFFERS, {"rider_id": rider_id})
        return result.all()

    # Counts what several riders can accept.
    async def count_open(self, rider_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Count the valid offers of many riders with a single query.

        Args:
            rider_ids: Riders whose offers to count.

        Returns:
            Number of offers per rider. Riders without any are left out.
        """
        rows = await self._session.execute(
            select(RiderOffer.rider_id, func.count())
            .join(RiderOffer.order)
            .where(RiderOffer.rider_id.in_(rider_ids), *_IS_OPEN)
            .group_by(RiderOffer.rider_id)
        )
        return {rider_id: number for rider_id, number in rows}
