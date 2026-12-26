"""Database operations on riders."""

import uuid
from collections.abc import Sequence

from sqlalchemy import bindparam, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, Rider
from app.models.enums import OrderStatus, RiderAvailability


# Reads riders. It never commits: the service does.
class RiderRepository:
    """Queries for riders and how busy they are."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Checks that a rider is registered.
    async def rider_exists(self, rider_id: uuid.UUID) -> bool:
        """Look for a rider without loading the row.

        Args:
            rider_id: Rider to look for.

        Returns:
            Whether the rider exists.
        """
        return await self._session.scalar(select(exists().where(Rider.id == rider_id)))

    # Loads a rider and keeps others from giving them orders.
    async def lock_rider(self, rider_id: uuid.UUID) -> Rider | None:
        """Load a rider with ``SELECT ... FOR UPDATE``.

        Everyone who gives a rider another active order must take this lock
        first and count the active orders afterwards, with a separate query. So
        two orders for one rider are decided one after the other. Lock the order
        before the rider.

        Args:
            rider_id: Rider to lock until the current transaction ends.

        Returns:
            The rider in the latest committed state, or None if unknown.
        """
        return await self._session.get(Rider, rider_id, with_for_update=True)

    # Finds out which riders can take another order.
    async def find_free_capacity(
        self, rider_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, int]:
        """Count the free places of many riders with a single query.

        Args:
            rider_ids: Riders to check.

        Returns:
            Number of further orders each rider can take. Riders who do not
            exist, are BUSY or have no free place are left out.
        """
        # literal_execute writes these constants into the SQL text. PostgreSQL
        # can then always use the index of active orders. With parameters it may
        # choose one plan for all values and read a rider's whole history.
        active_statuses = bindparam(
            "active_statuses",
            [OrderStatus.READY, OrderStatus.PICKED_UP],
            expanding=True,
            literal_execute=True,
        )
        active_orders = func.count(Order.id)
        rows = await self._session.execute(
            select(Rider.id, Rider.capacity - active_orders)
            # An outer join keeps riders without any active order.
            .outerjoin(
                Order,
                (Order.rider_id == Rider.id)
                & Order.current_status.in_(active_statuses),
            )
            # OFFLINE is deliberately not excluded. It is the default of the
            # column, and Redis alone knows who is online.
            .where(
                Rider.id.in_(rider_ids),
                Rider.availability_status != RiderAvailability.BUSY,
            )
            .group_by(Rider.id)
            .having(active_orders < Rider.capacity)
        )
        return {rider_id: free_places for rider_id, free_places in rows}
