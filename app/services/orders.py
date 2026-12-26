"""Business rules for creating, reading and progressing orders."""

import hashlib
import json
import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Actor, ActorRole
from app.exceptions.auth import AuthenticationError
from app.exceptions.orders import (
    IdempotencyConflictError,
    OrderAccessDeniedError,
    OrderNotFoundError,
    RestaurantNotFoundError,
)
from app.models import Order
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.orders import OrderRepository
from app.schemas.orders import CreateOrderRequest
from app.services.order_status import check_transition
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Summarises an order request for later comparison.
def fingerprint_order(request: CreateOrderRequest) -> str:
    """Hash the meaningful content of an order request.

    The validated values are used rather than the received JSON. Two texts can
    describe the same order with different spacing, field order or number
    formats, and their raw hashes would differ.

    Args:
        request: Validated request.

    Returns:
        A SHA-256 hash as 64 hexadecimal characters.
    """
    location = request.delivery_location
    # A JSON list keeps the values apart. Simply joining them would make
    # "1" + "23" and "12" + "3" identical.
    content = [
        str(request.restaurant_id),
        request.delivery_address,
        # Adding 0.0 turns -0.0, which is the same place, into 0.0.
        location.lat + 0.0,
        location.lng + 0.0,
        # Two fixed decimals make 500, 500.0 and 500.00 identical.
        f"{request.total:.2f}",
    ]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


# Creates orders, moves them forward and decides who may do what.
class OrderService:
    """Applies the rules for orders, each operation in one transaction."""

    # Stores what is needed to work with orders.
    def __init__(
        self,
        session: AsyncSession,
        repository: OrderRepository,
        notifier: TrackingNotifier,
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control the transaction.
            repository: Order queries that use the same session.
            notifier: Tells customers who are watching about changes.
        """
        self._session = session
        self._repository = repository
        self._notifier = notifier

    # Creates an order exactly once per idempotency key.
    async def create_order(
        self,
        customer_id: uuid.UUID,
        idempotency_key: str,
        request: CreateOrderRequest,
    ) -> tuple[Order, bool]:
        """Create an order, or return the one an earlier attempt created.

        Rider dispatch is not started and no outbox event is written. That
        happens later, when the restaurant marks the order as READY.

        Args:
            customer_id: The authenticated customer.
            idempotency_key: Key that identifies this attempt.
            request: Validated order.

        Returns:
            The order, and whether this call created it.

        Raises:
            AuthenticationError: If the customer no longer exists.
            RestaurantNotFoundError: If the restaurant does not exist.
            IdempotencyConflictError: If the key belongs to another request.
        """
        fingerprint = fingerprint_order(request)

        # begin() commits when the block ends normally, also through return.
        # Any exception rolls back everything done inside it.
        async with self._session.begin():
            if not await self._repository.customer_exists(customer_id):
                raise AuthenticationError
            if not await self._repository.restaurant_exists(request.restaurant_id):
                raise RestaurantNotFoundError

            order = await self._repository.add_order_if_new(
                {
                    "customer_id": customer_id,
                    "idempotency_key": idempotency_key,
                    "request_fingerprint": fingerprint,
                    "restaurant_id": request.restaurant_id,
                    "delivery_address": request.delivery_address,
                    "delivery_latitude": request.delivery_location.lat,
                    "delivery_longitude": request.delivery_location.lng,
                    "total_amount": request.total,
                }
            )
            if order is None:
                existing = await self._repository.get_order_by_key(
                    customer_id, idempotency_key
                )
                if existing.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError
                return existing, False

            # Only the request that created the order gets here, so a retry
            # can never add a second entry.
            await self._repository.add_initial_history(order)

        # Logged after the block, so only once the order is really committed.
        logger.info("Order created", extra={"order_id": str(order.id)})
        return order, True

    # Loads an order for someone who is part of it.
    async def get_order(self, actor: Actor, order_id: uuid.UUID) -> Order:
        """Return an order if the actor is involved in it.

        Args:
            actor: The authenticated caller.
            order_id: Order to load.

        Returns:
            The order.

        Raises:
            OrderNotFoundError: If the order does not exist.
            OrderAccessDeniedError: If the caller is not involved in it.
        """
        order = await self._repository.find_order(order_id)
        if order is None:
            raise OrderNotFoundError
        self._check_involved(actor, order)
        return order

    # Moves an order to another status.
    async def change_status(
        self, actor: Actor, order_id: uuid.UUID, new_status: OrderStatus
    ) -> Order:
        """Change an order's status exactly once, however many requests ask.

        The order stays locked from reading its status until the commit. Without
        the lock, two requests could both read ACCEPTED, both decide that READY
        is allowed, and both announce the order to dispatch.

        Everything happens in PostgreSQL. Redis is not needed: the event waits
        in the outbox table until the publisher sends it. Only the notification
        for live tracking uses Redis, and it may fail without consequences.

        Args:
            actor: The authenticated caller.
            order_id: Order to change.
            new_status: Status the caller wants.

        Returns:
            The order, unchanged if it already had the status.

        Raises:
            OrderNotFoundError: If the order does not exist.
            OrderAccessDeniedError: If the caller is not involved in it. This
                includes every rider while the order has none.
            PermissionDeniedError: If the step belongs to another role.
            InvalidStatusTransitionError: If the status cannot follow.
            OrderNotPaidError: If the order must be paid for first.
        """
        # begin() commits when the block ends normally, also through return, and
        # thereby releases the lock. Any exception undoes everything inside.
        async with self._session.begin():
            order = await self._repository.lock_order(order_id)
            if order is None:
                raise OrderNotFoundError
            self._check_involved(actor, order)
            previous_status = order.current_status
            must_change = check_transition(
                actor.role,
                previous_status,
                new_status,
                is_paid=order.payment_status is PaymentStatus.SUCCEEDED,
            )
            # A repeated request succeeds without a second history entry or event.
            if not must_change:
                return order

            # Only delivery ends the dispatch. READY leaves it at NOT_STARTED,
            # because no worker is looking for a rider yet.
            dispatch_status = order.dispatch_status
            if new_status is OrderStatus.DELIVERED:
                dispatch_status = DispatchStatus.COMPLETED
            await self._repository.change_status(order, new_status, dispatch_status)
            if new_status is OrderStatus.READY:
                await self._repository.add_ready_event(order)

        # Logged after the block, so only once the change is really committed.
        logger.info(
            "Order status changed",
            extra={
                "order_id": str(order.id),
                "previous_status": previous_status.value,
                "new_status": new_status.value,
            },
        )
        await self._notifier.order_changed(order.id)
        return order

    # Refuses everyone who is not part of an order.
    @staticmethod
    def _check_involved(actor: Actor, order: Order) -> None:
        """Check that an order belongs to the actor.

        Args:
            actor: The authenticated caller.
            order: Order they want to use.

        Raises:
            OrderAccessDeniedError: If they are not its customer, its
                restaurant or its assigned rider.
        """
        # Compare with the column that belongs to the caller's role. A match
        # also proves that the actor exists, because the column is a foreign
        # key. An order without a rider has None, which equals no ID.
        allowed_id = {
            ActorRole.CUSTOMER: order.customer_id,
            ActorRole.RESTAURANT: order.restaurant_id,
            ActorRole.RIDER: order.rider_id,
        }[actor.role]
        if actor.id != allowed_id:
            raise OrderAccessDeniedError
