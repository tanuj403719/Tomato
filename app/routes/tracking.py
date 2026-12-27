"""Endpoint for following an order live."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.controllers.tracking import TrackingController
from app.core.security import ActorRole, VerifiedToken
from app.core.sse import EventStreamResponse
from app.dependencies.auth import get_verified_token, require_role
from app.dependencies.tracking import get_tracking_controller
from app.schemas.common import ErrorResponse

router = APIRouter(prefix="/api/orders", tags=["Tracking"])


# Handles GET /api/orders/{order_id}/track.
@router.get(
    "/{order_id}/track",
    # The documentation cannot find it out from our own response class.
    status_code=status.HTTP_200_OK,
    response_class=EventStreamResponse,
    dependencies=[Depends(require_role(ActorRole.CUSTOMER))],
    responses={
        status.HTTP_200_OK: {
            "description": "Events until the order is delivered: snapshot, "
            "tracking_update, tracking_unavailable, completed, closed"
        },
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not the customer of this order",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The order does not exist",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "The demonstration has too many streams or requests",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "The state cannot be read now, or too many streams",
        },
    },
)
async def track_order(
    order_id: uuid.UUID,
    token: Annotated[VerifiedToken, Depends(get_verified_token)],
    controller: Annotated[TrackingController, Depends(get_tracking_controller)],
) -> EventStreamResponse:
    """Follow an order live, as its customer (Server-Sent Events).

    Swagger UI waits for the end of a response before it shows anything, so use
    `curl -N -H "Authorization: Bearer TOKEN" URL` instead.
    """
    return await controller.track_order(token, order_id)
