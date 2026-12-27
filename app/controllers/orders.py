"""Handling of order requests."""

import uuid
from collections.abc import Sequence

from app.core.pagination import Cursor
from app.core.security import Actor
from app.models.enums import OrderStatus
from app.schemas.orders import (
    CreateOrderRequest,
    OrderListResponse,
    OrderResponse,
    RejectOrderRequest,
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

    # Handles one request for a list of orders.
    async def list_orders(
        self,
        owner: Actor,
        statuses: Sequence[OrderStatus],
        cursor: str | None,
        limit: int,
    ) -> OrderListResponse:
        """Return one page of the caller's orders.

        Args:
            owner: The authenticated customer, restaurant or rider.
            statuses: Statuses to include; empty for all of them.
            cursor: ``next_cursor`` of the previous page, or None.
            limit: Most orders on the page.

        Returns:
            The response body.
        """
        after = Cursor.decode(cursor) if cursor is not None else None
        orders, end = await self._service.list_orders(owner, statuses, after, limit)
        return OrderListResponse(
            orders=[OrderResponse.from_order(order) for order in orders],
            next_cursor=end.encode() if end else None,
        )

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

    # Handles one request to reject an order.
    async def reject_order(
        self, actor: Actor, order_id: uuid.UUID, request: RejectOrderRequest
    ) -> OrderResponse:
        """Cancel a paid order for its restaurant.

        Args:
            actor: The authenticated caller.
            order_id: Order from the URL.
            request: Validated request body.

        Returns:
            The response body, with the order's current state.
        """
        return OrderResponse.from_order(
            await self._service.reject_order(actor, order_id, request.reason)
        )
