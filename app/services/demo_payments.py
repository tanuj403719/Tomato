"""The simulated payment system of the demonstration."""

import json
import time
import uuid

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Actor
from app.core.webhook_security import compute_signature
from app.exceptions.demo import DemoScopeError
from app.repositories.demo_sessions import DemoSession
from app.schemas.payments import PAYMENT_SUCCEEDED
from app.services.orders import OrderService


# Plays the part of an external payment system.
class DemoPaymentService:
    """Creates the message a real payment system would send.

    It does not mark anything as paid. The message has to pass the same signature check
    and the same rules as a real one.
    """

    # Stores what is needed to create a message.
    def __init__(
        self, session: AsyncSession, orders: OrderService, webhook_secret: SecretStr
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control the transaction.
            orders: The existing order rules, using the same session.
            webhook_secret: Secret shared with the payment webhook. It never leaves
                the server.
        """
        self._session = session
        self._orders = orders
        self._webhook_secret = webhook_secret

    # Writes and signs the message for one order.
    async def create_signed_event(
        self, demo: DemoSession, customer: Actor, order_id: uuid.UUID
    ) -> tuple[bytes, str]:
        """Create a ``payment.succeeded`` event for the full price of an order.

        The browser only says which order. Everything else comes from the server: the
        amount from PostgreSQL, the time, and the ID of the event. That ID depends only
        on the order, so repeating the payment repeats the same event, and the payment
        rules recognise it.

        Args:
            demo: The visitor's session.
            customer: The authenticated customer.
            order_id: Order to pay for.

        Returns:
            The body and the ``X-Signature`` header of the webhook request.

        Raises:
            DemoScopeError: If the token or the order belongs to another session.
            OrderNotFoundError: If the order does not exist.
            OrderAccessDeniedError: If it is another customer's order.
        """
        if customer.id not in demo.customer_ids:
            raise DemoScopeError
        # The transaction must end here, because the payment starts its own.
        async with self._session.begin():
            order = await self._orders.get_order(customer, order_id)
            if order.restaurant_id not in demo.restaurant_ids:
                raise DemoScopeError
            # Exact as a float: our amounts have at most ten digits.
            amount = float(order.total_amount)
        # SQLAlchemy would hand this copy to everyone who uses the same session later.
        # Until then, another request may have paid. So forget it: the payment rules
        # must read the order again, once they hold its lock.
        self._session.expunge(order)

        body = json.dumps(
            {
                "id": f"demo_payment_{order_id}",
                "type": PAYMENT_SUCCEEDED,
                "data": {"order_id": str(order_id), "amount": amount},
            }
        ).encode()
        timestamp = str(int(time.time()))
        signature = compute_signature(self._webhook_secret, timestamp, body)
        return body, f"t={timestamp},v1={signature}"
