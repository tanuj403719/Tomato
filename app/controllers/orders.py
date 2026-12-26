"""Handling of order requests."""

import uuid

from app.core.security import Actor
from app.schemas.orders import (
    CreateOrderRequest,
    OrderResponse,
    UpdateOrderStatusRequest,
)
from app.services.orders import OrderService


# Turns order requests into calls to the order service.
class OrderController:
    """Handles requests to create, read and progress orders."""

    # Stores the service.
    def __init__(self, service: OrderService) -> None:
        """Create the controller.

        Args:
            service: Service that applies the order rules.
        """
        self._service = service

    # Handles one attempt to place an order.
    async def create_order(
        self, customer: Actor, idempotency_key: str, request: CreateOrderRequest
    ) -> tuple[OrderResponse, bool]:
        """Create an order or repeat an earlier answer.

        Args:
            customer: The authenticated customer.
            idempotency_key: Value of the ``Idempotency-Key`` header.
            request: Validated request body.

        Returns:
            The response body, and whether a new order was created.
        """
        order, created = await self._service.create_order(
            customer.id, idempotency_key, request
        )
        return OrderResponse.from_order(order), created

    # Handles one request to read an order.
    async def get_order(self, actor: Actor, order_id: uuid.UUID) -> OrderResponse:
        """Return an order the caller is involved in.

        Args:
            actor: The authenticated caller.
            order_id: Order from the URL.

        Returns:
            The response body.
        """
        return OrderResponse.from_order(await self._service.get_order(actor, order_id))

    # Handles one request to change an order's status.
    async def change_status(
        self, actor: Actor, order_id: uuid.UUID, request: UpdateOrderStatusRequest
    ) -> OrderResponse:
        """Move an order to another status.

        Args:
            actor: The authenticated caller.
            order_id: Order from the URL.
            request: Validated request body.

        Returns:
            The response body, with the order's current state.
        """
        return OrderResponse.from_order(
            await self._service.change_status(actor, order_id, request.status)
        )
