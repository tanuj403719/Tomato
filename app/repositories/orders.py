"""Database operations on orders."""

import uuid
from collections.abc import Sequence

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Order, OrderStatusHistory, OutboxEvent, Restaurant
from app.models.enums import DispatchStatus, OrderStatus
from app.models.outbox_event import ORDER_READY_FOR_DISPATCH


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

    # Checks that a customer is registered.
    async def customer_exists(self, customer_id: uuid.UUID) -> bool:
        """Look for a customer without loading the row.

        Args:
            customer_id: Customer to look for.

        Returns:
            Whether the customer exists.
        """
        return await self._session.scalar(
            select(exists().where(Customer.id == customer_id))
        )

    # Checks that a restaurant is registered.
    async def restaurant_exists(self, restaurant_id: uuid.UUID) -> bool:
        """Look for a restaurant without loading the row.

        Args:
            restaurant_id: Restaurant to look for.

        Returns:
            Whether the restaurant exists.
        """
        return await self._session.scalar(
            select(exists().where(Restaurant.id == restaurant_id))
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
