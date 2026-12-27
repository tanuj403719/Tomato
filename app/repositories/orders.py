"""Database operations on orders."""

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Select, bindparam, exists, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Cursor
from app.core.security import Actor, ActorRole
from app.models import Customer, Order, OrderStatusHistory, OutboxEvent, Restaurant
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OrderStatus,
    PaymentStatus,
    RejectionReason,
)
from app.models.outbox_event import ORDER_READY_FOR_DISPATCH

# The column that says whose order it is.
_OWNER_COLUMNS = {
    ActorRole.CUSTOMER: Order.customer_id,
    ActorRole.RESTAURANT: Order.restaurant_id,
    ActorRole.RIDER: Order.rider_id,
}


# Cuts one page out of a list of orders.
def take_page(
    query: Select[tuple[Order]], after: Cursor | None, limit: int
) -> Select[tuple[Order]]:
    """Sort orders from new to old, and return those that follow a bookmark.

    Args:
        query: Orders to choose from.
        after: Last order of the previous page, or None for the first page.
        limit: Most orders on the page.
    """
    if after is not None:
        # Compares the date first, and the ID only if the dates are equal. PostgreSQL
        # jumps to this place in the index, however far back it is.
        query = query.where(
            tuple_(Order.created_at, Order.id) < tuple_(after.created_at, after.id)
        )
    return query.order_by(Order.created_at.desc(), Order.id.desc()).limit(limit)


# Reads and writes orders. It never commits: the service does.
class OrderRepository:
    """Queries for orders and the rows an order depends on."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Loads the customer of a new order.
    async def find_customer(self, customer_id: uuid.UUID) -> Customer | None:
        """Load a customer.

        Args:
            customer_id: Customer to load.

        Returns:
            The customer, or None if there is none.
        """
        return await self._session.get(Customer, customer_id)

    # Counts the orders of a demonstration.
    async def count_demo_orders(self, demo_session_id: uuid.UUID) -> int:
        """Return how many orders were placed there, whatever became of them.

        Args:
            demo_session_id: Demonstration whose orders to count.
        """
        return await self._session.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.demo_session_id == demo_session_id)
        )

    # Checks that a customer may order at a restaurant.
    async def restaurant_exists(
        self, restaurant_id: uuid.UUID, demo_session_id: uuid.UUID | None
    ) -> bool:
        """Look for a restaurant without loading the row.

        Args:
            restaurant_id: Restaurant to look for.
            demo_session_id: Demonstration of the customer, or None for an ordinary
                customer. The restaurant must have the same value.

        Returns:
            Whether the restaurant exists there.
        """
        # SQLAlchemy turns "== None" into IS NULL.
        return await self._session.scalar(
            select(
                exists().where(
                    Restaurant.id == restaurant_id,
                    Restaurant.demo_session_id == demo_session_id,
                )
            )
        )

    # Loads an order by its ID.
    async def find_order(self, order_id: uuid.UUID) -> Order | None:
        """Load an order without its related rows.

        Args:
            order_id: Order to load.

        Returns:
            The order, or None if it does not exist.
        """
        return await self._session.get(Order, order_id)

    # Loads several orders at once.
    async def find_orders(self, order_ids: Sequence[uuid.UUID]) -> Sequence[Order]:
        """Load orders with a single query, without their related rows.

        Args:
            order_ids: Orders to load.

        Returns:
            The orders that exist, in any sequence.
        """
        result = await self._session.scalars(
            select(Order).where(Order.id.in_(order_ids))
        )
        return result.all()

    # Loads one page of somebody's orders.
    async def list_orders(
        self,
        owner: Actor,
        statuses: Sequence[OrderStatus],
        after: Cursor | None,
        limit: int,
    ) -> Sequence[Order]:
        """Load an owner's orders, newest first, with a single query.

        The filter by owner is always there, so no combination of the other
        arguments can return somebody else's order.

        Args:
            owner: The customer, restaurant or rider whose orders are wanted. A rider
                owns the orders that were assigned to them.
            statuses: Statuses to include; empty for all of them.
            after: Last order of the previous page, or None for the first page.
            limit: Most orders to load.

        Returns:
            The orders, newest first.
        """
        query = select(Order).where(_OWNER_COLUMNS[owner.role] == owner.id)
        if statuses:
            query = query.where(Order.current_status.in_(statuses))
        result = await self._session.scalars(take_page(query, after, limit))
        return result.all()

    # Loads an order and keeps others from changing it.
    async def lock_order(self, order_id: uuid.UUID) -> Order | None:
        """Load an order with ``SELECT ... FOR UPDATE``.

        If another transaction holds the lock, PostgreSQL waits until it ends
        and then returns the row as that transaction left it. Reading an order
        without this method is not blocked.

        Args:
            order_id: Order to lock until the current transaction ends.

        Returns:
            The order in its latest committed state, or None if it does not
            exist.
        """
        return await self._session.get(Order, order_id, with_for_update=True)

    # Reads the clock that decides about deadlines.
    async def current_time(self) -> datetime:
        """Return the time of PostgreSQL at this moment.

        ``now()`` would be the start of the transaction. If the transaction had to wait
        for a lock, that time is already in the past.
        """
        return await self._session.scalar(select(func.clock_timestamp()))

    # Loads orders that no restaurant has accepted in time.
    async def lock_overdue_orders(self, limit: int) -> Sequence[Order]:
        """Lock paid orders whose deadline has passed, the most overdue first.

        ``now()`` is the start of the transaction, so it is never later than the actual
        time. No order is cancelled too early.

        ``SKIP LOCKED`` passes over orders that somebody else is changing right now.
        When PostgreSQL gets a lock, it checks the conditions again with the newest
        state. So an order that was accepted a moment ago is never returned.

        Args:
            limit: Most orders to lock.

        Returns:
            The orders, locked until the current transaction ends.
        """
        result = await self._session.scalars(
            select(Order)
            .where(
                # Written into the SQL text, so that PostgreSQL can always use the small
                # index of waiting orders. See ``riders.py``.
                Order.current_status
                == bindparam("waiting", OrderStatus.PLACED, literal_execute=True),
                Order.acceptance_deadline <= func.now(),
            )
            .order_by(Order.acceptance_deadline)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return result.all()

    # Loads the order that was created with an idempotency key.
    async def get_order_by_key(
        self, customer_id: uuid.UUID, idempotency_key: str
    ) -> Order:
        """Load the order a customer created with a key.

        Call this only after ``add_order_if_new`` reported that it exists.

        Args:
            customer_id: Customer who used the key.
            idempotency_key: Key sent with the original request.

        Returns:
            The existing order.
        """
        result = await self._session.scalars(
            select(Order).where(
                Order.customer_id == customer_id,
                Order.idempotency_key == idempotency_key,
            )
        )
        return result.one()

    # Creates an order unless the customer already used the key.
    async def add_order_if_new(self, values: dict[str, object]) -> Order | None:
        """Insert an order in one atomic step.

        If another transaction is inserting the same customer and key,
        PostgreSQL waits for it to finish. If it commits, nothing is inserted
        here. If it rolls back, this insert goes ahead.

        Args:
            values: Column values. The database fills in the three statuses.

        Returns:
            The new order, or None if the key was already used.
        """
        return await self._session.scalar(
            insert(Order)
            .values(values)
            .on_conflict_do_nothing(index_elements=["customer_id", "idempotency_key"])
            .returning(Order)
        )

    # Starts the history of a new order.
    async def add_initial_history(self, order: Order) -> None:
        """Record the first status of an order.

        Args:
            order: Order that was created in this transaction.
        """
        self._session.add(
            OrderStatusHistory(
                order_id=order.id,
                previous_status=None,
                new_status=order.current_status,
            )
        )
        await self._session.flush()

    # Moves an order to its next status.
    async def change_status(
        self, order: Order, new_status: OrderStatus, dispatch_status: DispatchStatus
    ) -> None:
        """Update an order and record the change in its history.

        One method does both, so no status can change without a trace. Both
        statuses are part of one UPDATE, because PostgreSQL checks after each
        statement that they fit together.

        Args:
            order: Order that was locked by ``lock_order``.
            new_status: Status to enter.
            dispatch_status: Dispatch status that belongs to it.
        """
        self._session.add(
            OrderStatusHistory(
                order_id=order.id,
                previous_status=order.current_status,
                new_status=new_status,
            )
        )
        order.current_status = new_status
        order.dispatch_status = dispatch_status
        await self._session.flush()

    # Stops an order and promises the money back.
    async def cancel(
        self,
        order: Order,
        reason: CancellationReason,
        rejection_reason: RejectionReason | None,
    ) -> None:
        """Cancel a paid order, and record the change in its history.

        All columns are part of one UPDATE, because PostgreSQL checks after each
        statement that a cancelled order does not keep the money.

        Use ``cancel_paid_order`` in ``app/services/cancellation.py`` instead of calling
        this directly. It also creates the refund.

        Args:
            order: Order that was locked, paid and not yet accepted.
            reason: Why it is cancelled.
            rejection_reason: What the restaurant said, if it rejected the order.
        """
        order.payment_status = PaymentStatus.REFUND_PENDING
        order.cancelled_at = func.now()
        order.cancellation_reason = reason
        order.rejection_reason = rejection_reason
        await self.change_status(order, OrderStatus.CANCELLED, DispatchStatus.CANCELLED)
        # PostgreSQL has chosen the time, and the answer to the restaurant shows it.
        await self._session.refresh(order, ["cancelled_at"])

    # Gives an order to a rider.
    async def assign_rider(self, order: Order, rider_id: uuid.UUID) -> None:
        """Record who delivers an order.

        ``current_status`` stays READY until the rider collects the food, so
        there is no entry in the status history.

        Args:
            order: Order that was locked by ``lock_order``.
            rider_id: Rider who was locked, and who has a free place.
        """
        order.rider_id = rider_id
        order.dispatch_status = DispatchStatus.ASSIGNED
        await self._session.flush()

    # Announces that an order needs a rider.
    async def add_ready_event(self, order: Order) -> None:
        """Save an event for the outbox publisher.

        The row's own ``id`` identifies the event, and ``event_type`` says what
        happened, so the payload does not repeat them. Nothing is sent here.

        Args:
            order: Order that became READY in this transaction.
        """
        self._session.add(
            OutboxEvent(
                order_id=order.id,
                event_type=ORDER_READY_FOR_DISPATCH,
                # JSON has no UUID type, so the IDs are stored as text.
                payload={
                    "order_id": str(order.id),
                    "restaurant_id": str(order.restaurant_id),
                },
            )
        )
        await self._session.flush()
