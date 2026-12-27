"""Business rules for creating, reading and progressing orders."""

import hashlib
import json
import logging
import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Cursor
from app.core.security import Actor, ActorRole
from app.exceptions.auth import AuthenticationError
from app.exceptions.limits import DemoOrderQuotaError
from app.exceptions.orders import (
    AcceptanceExpiredError,
    IdempotencyConflictError,
    OrderAccessDeniedError,
    OrderNotFoundError,
    RestaurantNotFoundError,
)
from app.models import Order
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OrderStatus,
    PaymentStatus,
    RejectionReason,
)
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.orders import OrderRepository
from app.schemas.orders import CreateOrderRequest
from app.services.cancellation import cancel_paid_order
from app.services.order_status import check_rejection, check_transition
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
        scopes: DemoScopeRepository,
        notifier: TrackingNotifier,
        demo_max_orders: int,
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control the transaction.
            repository: Order queries that use the same session.
            scopes: Knows which demonstrations are running, with the same session.
            notifier: Tells customers who are watching about changes.
            demo_max_orders: Most orders of one demonstration. Ordinary customers have
                no such limit.
        """
        self._session = session
        self._repository = repository
        self._scopes = scopes
        self._notifier = notifier
        self._demo_max_orders = demo_max_orders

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
            AuthenticationError: If the customer no longer exists, or if their
                demonstration has ended.
            RestaurantNotFoundError: If the restaurant does not exist, or belongs to
                another demonstration.
            IdempotencyConflictError: If the key belongs to another request.
            DemoOrderQuotaError: If their demonstration has too many orders.
        """
        fingerprint = fingerprint_order(request)

        # begin() commits when the block ends normally, also through return.
        # Any exception rolls back everything done inside it.
        async with self._session.begin():
            customer = await self._repository.find_customer(customer_id)
            if customer is None:
                raise AuthenticationError
            # A restaurant of another demonstration does not exist for this customer.
            # The answer is the same as for an unknown ID, so it reveals nothing.
            if not await self._repository.restaurant_exists(
                request.restaurant_id, customer.demo_session_id
            ):
                raise RestaurantNotFoundError

            order = await self._repository.add_order_if_new(
                {
                    "customer_id": customer_id,
                    # Copied from the stored customer, never from the request. From
                    # here on, the order itself says which riders may see it.
                    "demo_session_id": customer.demo_session_id,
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

            # Only the request that created the order gets here. So a retry never adds
            # a second entry, and never counts against the limit of a demonstration.
            if customer.demo_session_id is not None:
                await self._check_demo(customer.demo_session_id)
            await self._repository.add_initial_history(order)

        # Logged after the block, so only once the order is really committed.
        logger.info("Order created", extra={"order_id": str(order.id)})
        return order, True

    # Decides whether a demonstration may have one more order.
    async def _check_demo(self, demo_session_id: uuid.UUID) -> None:
        """Refuse a new order if its demonstration is over or has too many.

        The order was inserted a moment ago, in the same transaction. An error here
        undoes that, as if it had never existed.

        Counting needs a lock. Otherwise, two requests could count at the same moment,
        both see one free place, and both take it. With the lock, the second one counts
        after the first one has been saved. The limit is for all customers of the
        demonstration together, so the lock is on the demonstration.

        Args:
            demo_session_id: The demonstration.

        Raises:
            AuthenticationError: If it ended after the token was checked.
            DemoOrderQuotaError: If this order is one too many.
        """
        if not await self._scopes.lock_for_counting(demo_session_id):
            raise AuthenticationError("The demo session has ended")
        number = await self._repository.count_demo_orders(demo_session_id)
        if number > self._demo_max_orders:
            raise DemoOrderQuotaError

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

    # Loads one page of the caller's own orders.
    async def list_orders(
        self,
        owner: Actor,
        statuses: Sequence[OrderStatus],
        after: Cursor | None,
        limit: int,
    ) -> tuple[Sequence[Order], Cursor | None]:
        """Return a page of orders, newest first.

        Args:
            owner: The authenticated customer, restaurant or rider.
            statuses: Statuses to include; empty for all of them.
            after: Where the previous page ended, or None for the first page.
            limit: Most orders on the page.

        Returns:
            The orders, and where this page ends, or None if it is the last one.
        """
        # One more than needed: if it exists, there is another page. That is
        # much cheaper than counting all orders.
        orders = await self._repository.list_orders(owner, statuses, after, limit + 1)
        if len(orders) <= limit:
            return orders, None
        page = orders[:limit]
        return page, Cursor(page[-1].created_at, page[-1].id)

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
            AcceptanceExpiredError: If the restaurant accepts too late.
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
            if new_status is OrderStatus.ACCEPTED:
                await self._check_deadline(order)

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

    # Lets a restaurant say no.
    async def reject_order(
        self, actor: Actor, order_id: uuid.UUID, rejection_reason: RejectionReason
    ) -> Order:
        """Cancel a paid order for its restaurant, and give the money back.

        The refund is written down in the same transaction, and a worker does it. The
        answer to the restaurant does not wait for that.

        The lock on the order decides between a restaurant that rejects, one that
        accepts in another window, and the worker that looks for overdue orders. Whoever
        gets it first wins, and the others see the result.

        Args:
            actor: The authenticated caller.
            order_id: Order to reject.
            rejection_reason: Why the restaurant cannot prepare it.

        Returns:
            The cancelled order, unchanged if the restaurant had rejected it before.

        Raises:
            OrderNotFoundError: If the order does not exist.
            OrderAccessDeniedError: If the caller is not involved in it.
            PermissionDeniedError: If the caller is not a restaurant.
            InvalidStatusTransitionError: If the order was accepted before.
            OrderNotPaidError: If nobody has paid for it yet.
            AcceptanceExpiredError: If the time to decide is over. The order is then
                cancelled anyway, but because of the timeout.
        """
        async with self._session.begin():
            order = await self._repository.lock_order(order_id)
            if order is None:
                raise OrderNotFoundError
            self._check_involved(actor, order)
            must_change = check_rejection(
                actor.role,
                order.current_status,
                order.cancellation_reason,
                is_paid=order.payment_status is not PaymentStatus.PENDING,
            )
            # A repeated request succeeds. The first reason counts, and there is no
            # second refund.
            if not must_change:
                return order
            await self._check_deadline(order)
            await cancel_paid_order(
                self._session,
                order,
                CancellationReason.RESTAURANT_REJECTED,
                rejection_reason,
            )

        logger.info(
            "Order rejected by its restaurant",
            extra={"order_id": str(order.id), "reason": rejection_reason.value},
        )
        await self._notifier.order_changed(order.id)
        return order

    # Refuses decisions that come too late.
    async def _check_deadline(self, order: Order) -> None:
        """Check that the restaurant may still decide about an order.

        The exact limit: a decision counts while the clock of PostgreSQL shows less than
        the deadline. At the deadline itself, it is too late. The worker cancels from
        the deadline on, so there is no moment in which both are possible, and none in
        which neither is.

        The clock is read after the order was locked. Whoever waited for the lock until
        the deadline had passed is too late, even if the request arrived in time.

        Args:
            order: Order that was locked.

        Raises:
            AcceptanceExpiredError: If the deadline has passed, also if no worker has
                cancelled the order yet.
        """
        deadline = order.acceptance_deadline
        # Orders that were paid before there were deadlines have none.
        if deadline is None:
            return
        if await self._repository.current_time() >= deadline:
            raise AcceptanceExpiredError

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
