"""Database operations on riders."""

import uuid
from collections.abc import Sequence

from sqlalchemy import bindparam, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, Rider
from app.models.enums import OrderStatus, RiderAvailability

# Connects a rider with the orders they are carrying now.
#
# literal_execute writes these constants into the SQL text. PostgreSQL can then always
# use the index of active orders. With parameters it may choose one plan for all values
# and read a rider's whole history.
_IS_ACTIVE_ORDER_OF_RIDER = (Order.rider_id == Rider.id) & Order.current_status.in_(
    bindparam(
        "active_statuses",
        [OrderStatus.READY, OrderStatus.PICKED_UP],
        expanding=True,
        literal_execute=True,
    )
)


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
    async def rider_exists(
        self, rider_id: uuid.UUID, demo_session_id: uuid.UUID | None = None
    ) -> bool:
        """Look for a rider without loading the row.

        Args:
            rider_id: Rider to look for.
            demo_session_id: Demonstration to which the rider must belong, or None if
                they must be an ordinary rider.

        Returns:
            Whether the rider exists there.
        """
        # SQLAlchemy turns "== None" into IS NULL.
        return await self._session.scalar(
            select(
                exists().where(
                    Rider.id == rider_id, Rider.demo_session_id == demo_session_id
                )
            )
        )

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

    # Loads a rider together with how busy they are.
    async def find_with_active_orders(
        self, rider_id: uuid.UUID
    ) -> tuple[Rider, int] | None:
        """Load a rider and count their active orders with a single query.

        An index holds only active orders, and a rider has at most three of them. So
        this stays cheap, however many orders the rider has ever delivered.

        Args:
            rider_id: Rider to load.

        Returns:
            The rider and the number of orders that are READY or PICKED_UP, or None
            if the rider is unknown.
        """
        rows = await self._session.execute(
            select(Rider, func.count(Order.id))
            .outerjoin(Order, _IS_ACTIVE_ORDER_OF_RIDER)
            .where(Rider.id == rider_id)
            .group_by(Rider.id)
        )
        row = rows.one_or_none()
        return None if row is None else (row[0], row[1])

    # Loads several riders together with how busy they are.
    async def list_with_active_orders(
        self, rider_ids: Sequence[uuid.UUID], demo_session_id: uuid.UUID | None
    ) -> list[tuple[Rider, int]]:
        """Load riders and count their active orders, all with a single query.

        Args:
            rider_ids: Riders to load. There is deliberately no way to ask for all.
            demo_session_id: Scope to which they must belong. Others are left out.

        Returns:
            Each rider with the number of orders that are READY or PICKED_UP, sorted by
            name.
        """
        rows = await self._session.execute(
            select(Rider, func.count(Order.id))
            .outerjoin(Order, _IS_ACTIVE_ORDER_OF_RIDER)
            .where(Rider.id.in_(rider_ids), Rider.demo_session_id == demo_session_id)
            .group_by(Rider.id)
            .order_by(Rider.name, Rider.id)
        )
        return [(rider, active_orders) for rider, active_orders in rows]

    # Finds out which riders can take another order.
    async def find_free_capacity(
        self,
        rider_ids: Sequence[uuid.UUID],
        demo_session_id: uuid.UUID | None = None,
    ) -> dict[uuid.UUID, int]:
        """Count the free places of many riders with a single query.

        Args:
            rider_ids: Riders to check.
            demo_session_id: Demonstration that needs a rider, or None for an ordinary
                order.

        Returns:
            Number of further orders each rider can take. Riders who do not
            exist, belong to another scope, are BUSY or have no free place are left
            out.
        """
        active_orders = func.count(Order.id)
        rows = await self._session.execute(
            select(Rider.id, Rider.capacity - active_orders)
            # An outer join keeps riders without any active order.
            .outerjoin(Order, _IS_ACTIVE_ORDER_OF_RIDER)
            # OFFLINE is deliberately not excluded. It is the default of the
            # column, and Redis alone knows who is online.
            .where(
                Rider.id.in_(rider_ids),
                Rider.demo_session_id == demo_session_id,
                Rider.availability_status != RiderAvailability.BUSY,
            )
            .group_by(Rider.id)
            .having(active_orders < Rider.capacity)
        )
        return {rider_id: free_places for rider_id, free_places in rows}
