"""Helpers for tests of cancelled orders and refunds."""

import asyncio
import json
import uuid
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

from httpx import AsyncClient, Response
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.db.postgres import create_session_factory
from app.dependencies.tracking import create_tracking_notifier
from app.models import Order, Refund, RefundEvent
from app.models.enums import CancellationReason, OrderStatus, PaymentStatus
from app.services.cancellation import AcceptanceTimeoutService
from app.services.refunds import RefundProvider, RefundService
from tests.helpers import sign_webhook
from tests.integration.conftest import WEBHOOK_SECRET
from tests.integration.factories import make_order
from tests.integration.order_api import TestActor, make_actor


# Plays a payment system that can break.
class FakeProvider:
    """A payment system that keeps the promise of idempotency keys.

    Attributes:
        calls: Key of every request, in sequence, also of those that failed.
        paid_back: How much money left the account for each key. A second request with
            the same key adds nothing here, exactly like in a real payment system.
        failures: How many of the next requests fail.
    """

    # Starts with an empty account book.
    def __init__(self, failures: int = 0) -> None:
        """Create the payment system.

        Args:
            failures: How many of the first requests fail.
        """
        self.calls: list[str] = []
        self.paid_back: dict[str, Decimal] = {}
        self.failures = failures

    # Handles a request.
    async def refund(self, idempotency_key: str, amount: Decimal) -> str:
        """Give money back, or fail.

        Args:
            idempotency_key: Names the refund.
            amount: How much to give back.

        Raises:
            ConnectionError: If this request was meant to fail.
        """
        self.calls.append(idempotency_key)
        # Let the other tasks of a test run, like a real network does.
        await asyncio.sleep(0)
        if self.failures:
            self.failures -= 1
            raise ConnectionError("the payment system cannot be reached")
        self.paid_back.setdefault(idempotency_key, amount)
        return f"receipt_{idempotency_key}"


# Holds an order with the people who may use it.
class PaidOrder:
    """A paid order that waits for its restaurant.

    Attributes:
        id: ID of the order.
        customer: Who ordered it.
        restaurant: Who has to answer.
    """

    # Issues tokens for both.
    def __init__(self, order: Order) -> None:
        """Remember an order that was saved.

        Args:
            order: The order.
        """
        self.id: uuid.UUID = order.id
        self.customer = make_actor(
            ActorRole.CUSTOMER,
            str(order.customer_id),
            demo_session_id=order.demo_session_id,
        )
        self.restaurant = make_actor(
            ActorRole.RESTAURANT,
            str(order.restaurant_id),
            demo_session_id=order.demo_session_id,
        )


# Saves orders that a customer has paid some time ago.
async def add_paid_orders(
    engine: AsyncEngine,
    count: int,
    seconds_left: float | None = 120,
    **overrides: Any,
) -> list[PaidOrder]:
    """Save paid orders that no restaurant has answered yet.

    The deadline is calculated by PostgreSQL, whose clock decides later.

    Args:
        engine: Engine connected to the test database.
        count: How many orders.
        seconds_left: Time until the deadline, negative if it has passed. None for an
            order from the time before there were deadlines.
        **overrides: Order values that replace the defaults.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        now = await session.scalar(select(func.clock_timestamp()))
        deadline = None
        if seconds_left is not None:
            deadline = now + timedelta(seconds=seconds_left)
        values = {
            "payment_status": PaymentStatus.SUCCEEDED,
            "paid_at": now - timedelta(seconds=120),
            "acceptance_deadline": deadline,
        }
        orders = [make_order(**(values | overrides)) for _ in range(count)]
        session.add_all(orders)
    return [PaidOrder(order) for order in orders]


# Saves a single paid order.
async def add_paid_order(
    engine: AsyncEngine, seconds_left: float | None = 120, **overrides: Any
) -> PaidOrder:
    """Save one paid order. The arguments are those of ``add_paid_orders``.

    Args:
        engine: Engine connected to the test database.
        seconds_left: Time until the deadline.
        **overrides: Order values that replace the defaults.
    """
    [order] = await add_paid_orders(engine, 1, seconds_left, **overrides)
    return order


# Pays for an order the way the payment sender does.
async def send_payment(
    client: AsyncClient, order_id: uuid.UUID | str, event_id: str | None = None
) -> Response:
    """Send a signed payment event for 500.00.

    Args:
        client: Client for the application.
        order_id: Order that was paid.
        event_id: ID of the event. A new one when omitted.
    """
    body = json.dumps(
        {
            "id": event_id or f"payment_event_{uuid.uuid4().hex}",
            "type": "payment.succeeded",
            "data": {"order_id": str(order_id), "amount": 500},
        }
    ).encode()
    return await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"X-Signature": sign_webhook(body, WEBHOOK_SECRET)},
    )


# Answers for a restaurant.
async def set_status(
    client: AsyncClient, order_id: uuid.UUID, actor: TestActor, status: str = "ACCEPTED"
) -> Response:
    """Ask for another status of an order.

    Args:
        client: Client for the application.
        order_id: Order to change.
        actor: Who asks.
        status: The status they want.
    """
    return await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": status},
        headers=actor.headers,
    )


# Says no for a restaurant.
async def reject(
    client: AsyncClient,
    order_id: uuid.UUID,
    actor: TestActor,
    reason: str = "KITCHEN_TOO_BUSY",
) -> Response:
    """Reject an order.

    Args:
        client: Client for the application.
        order_id: Order to reject.
        actor: Who rejects it.
        reason: Why.
    """
    return await client.post(
        f"/api/orders/{order_id}/reject",
        json={"reason": reason},
        headers=actor.headers,
    )


# Reads the refunds of an order.
async def load_refunds(engine: AsyncEngine, order_id: uuid.UUID) -> Sequence[Refund]:
    """Return the committed refunds of an order. There must never be two.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose refunds to load.
    """
    async with AsyncSession(engine) as session:
        result = await session.scalars(
            select(Refund).where(Refund.order_id == order_id)
        )
        return result.all()


# Reads the history of a refund.
async def load_refund_events(engine: AsyncEngine, order_id: uuid.UUID) -> list[str]:
    """Return what has happened to the refund of an order, in sequence.

    Args:
        engine: Engine connected to the test database.
        order_id: The cancelled order.
    """
    async with AsyncSession(engine) as session:
        result = await session.scalars(
            select(RefundEvent.event_type)
            .join(Refund, Refund.id == RefundEvent.refund_id)
            .where(Refund.order_id == order_id)
            .order_by(RefundEvent.occurred_at)
        )
        return [event_type.value for event_type in result]


# Checks the state after any cancellation of a paid order.
async def assert_cancelled(
    engine: AsyncEngine, order_id: uuid.UUID, reason: CancellationReason
) -> Order:
    """Fail unless an order is cancelled and has exactly one refund for all its money.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to look at.
        reason: Why it must have been cancelled.

    Returns:
        The order.
    """
    async with AsyncSession(engine) as session:
        order = await session.get_one(Order, order_id)
    [refund] = await load_refunds(engine, order_id)
    assert order.current_status is OrderStatus.CANCELLED
    assert order.cancellation_reason is reason
    assert order.cancelled_at is not None
    assert (refund.amount, refund.reason) == (order.total_amount, reason)
    return order


# Makes the next attempt of a refund due.
async def make_refund_due(engine: AsyncEngine, order_id: uuid.UUID) -> float:
    """Let the time until the next attempt pass without waiting.

    Args:
        engine: Engine connected to the test database.
        order_id: The cancelled order.

    Returns:
        How many seconds there were still to wait.
    """
    async with AsyncSession(engine) as session, session.begin():
        seconds = await session.scalar(
            select(func.extract("epoch", Refund.available_at - func.now())).where(
                Refund.order_id == order_id
            )
        )
        await session.execute(
            update(Refund)
            .where(Refund.order_id == order_id)
            .values(available_at=func.now() - timedelta(seconds=1))
        )
    return float(seconds)


# Builds the service that looks for overdue orders.
def make_timeouts(
    engine: AsyncEngine, redis: Redis, settings: Settings, name: str = "test"
) -> AcceptanceTimeoutService:
    """Return a service that a test controls round by round.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        name: Name of the worker in the logs.
    """
    return AcceptanceTimeoutService(
        create_session_factory(engine),
        create_tracking_notifier(settings, redis),
        settings,
        name,
    )


# Builds the service that gives money back.
def make_refunds(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    provider: RefundProvider,
    name: str = "test",
) -> RefundService:
    """Return a service that a test controls round by round.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        provider: The payment system.
        name: Name of the worker in the logs.
    """
    return RefundService(
        create_session_factory(engine),
        provider,
        create_tracking_notifier(settings, redis),
        settings,
        name,
    )
