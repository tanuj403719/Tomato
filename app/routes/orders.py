"""Order endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response, status

from app.controllers.orders import OrderController
from app.core.security import Actor, ActorRole
from app.dependencies.auth import get_current_actor, require_role
from app.dependencies.orders import get_order_controller
from app.schemas.common import ErrorResponse
from app.schemas.orders import (
    CreateOrderRequest,
    OrderResponse,
    UpdateOrderStatusRequest,
)

router = APIRouter(
    prefix="/api/orders",
    tags=["Orders"],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        }
    },
)


# Handles POST /api/orders.
@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": OrderResponse,
            "description": "This request was handled before; the existing order",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not a customer",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The restaurant does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "The key was already used with a different request",
        },
    },
)
async def create_order(
    body: CreateOrderRequest,
    response: Response,
    customer: Annotated[Actor, Depends(require_role(ActorRole.CUSTOMER))],
    controller: Annotated[OrderController, Depends(get_order_controller)],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=255,
            # Visible ASCII characters only.
            pattern=r"^[\x21-\x7E]+$",
            description="Unique per order. Send the same key again when retrying.",
        ),
    ],
) -> OrderResponse:
    """Place an order as the authenticated customer.

    Repeating a request with the same key returns the existing order in its
    current state. Placing an order does not start rider dispatch.
    """
    order, created = await controller.create_order(customer, idempotency_key, body)
    if not created:
        response.status_code = status.HTTP_200_OK
    return order


# Handles GET /api/orders/{order_id}.
@router.get(
    "/{order_id}",
    responses={
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not involved in this order",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The order does not exist",
        },
    },
)
async def get_order(
    order_id: uuid.UUID,
    actor: Annotated[Actor, Depends(get_current_actor)],
    controller: Annotated[OrderController, Depends(get_order_controller)],
) -> OrderResponse:
    """Return an order to its customer, restaurant or assigned rider."""
    return await controller.get_order(actor, order_id)


# Handles POST /api/orders/{order_id}/status.
@router.post(
    "/{order_id}/status",
    responses={
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not involved in this order, "
            "or this step belongs to another role",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The order does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "The status cannot follow the current one, "
            "or the order has not been paid",
        },
    },
)
async def change_order_status(
    order_id: uuid.UUID,
    body: UpdateOrderStatusRequest,
    actor: Annotated[Actor, Depends(get_current_actor)],
    controller: Annotated[OrderController, Depends(get_order_controller)],
) -> OrderResponse:
    """Move an order one step forward.

    PLACED → ACCEPTED → READY by its restaurant, then READY → PICKED_UP →
    DELIVERED by its assigned rider. Asking for the current status again changes
    nothing and returns 200.
    """
    return await controller.change_status(actor, order_id, body)
