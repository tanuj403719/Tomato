"""Rider endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.controllers.riders import (
    OfferAcceptanceController,
    RiderController,
    RiderOfferController,
)
from app.core.security import Actor, ActorRole
from app.dependencies.auth import require_role
from app.dependencies.limits import limit_acceptances, limit_locations
from app.dependencies.riders import (
    get_offer_acceptance_controller,
    get_rider_controller,
    get_rider_offer_controller,
)
from app.schemas.common import ErrorResponse
from app.schemas.riders import (
    OfferAcceptanceResponse,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOfferResponse,
    RiderStatusResponse,
)

router = APIRouter(prefix="/api/riders", tags=["Riders"])


# Handles GET /api/riders/{rider_id}.
@router.get(
    "/{rider_id}",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not this rider",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The rider does not exist",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Nobody can say right now whether the rider is online",
        },
    },
)
async def get_rider_status(
    rider_id: uuid.UUID,
    rider: Annotated[Actor, Depends(require_role(ActorRole.RIDER))],
    controller: Annotated[RiderController, Depends(get_rider_controller)],
) -> RiderStatusResponse:
    """Return how many orders the authenticated rider carries, and their presence."""
    return await controller.get_status(rider, rider_id)


# Handles POST /api/riders/{rider_id}/location.
@router.post(
    "/{rider_id}/location",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not this rider",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The rider does not exist",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "The location could not be stored; try again",
        },
    },
)
async def update_rider_location(
    rider_id: uuid.UUID,
    body: RiderLocationRequest,
    rider: Annotated[Actor, Depends(limit_locations)],
    controller: Annotated[RiderController, Depends(get_rider_controller)],
) -> RiderLocationResponse:
    """Report the authenticated rider's current location.

    Riders send this every 5 seconds. It also marks the rider as online, until
    no update has arrived for 60 seconds.
    """
    return await controller.update_location(rider, rider_id, body)


# Handles GET /api/riders/{rider_id}/offers.
@router.get(
    "/{rider_id}/offers",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not this rider",
        },
    },
)
async def list_rider_offers(
    rider_id: uuid.UUID,
    rider: Annotated[Actor, Depends(require_role(ActorRole.RIDER))],
    controller: Annotated[RiderOfferController, Depends(get_rider_offer_controller)],
) -> list[RiderOfferResponse]:
    """List the orders the authenticated rider can accept right now.

    An offer is a question, not an assignment: other riders may have one for the
    same order. The list is empty if there are none. Reading it changes nothing.
    """
    return await controller.list_offers(rider, rider_id)


# Handles POST /api/riders/{rider_id}/offers/{offer_id}/accept.
@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "The token is missing, invalid or expired",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The caller is not this rider, "
            "or the offer was made to another rider",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The offer does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "The offer is over, the order has a rider, or the "
            "rider is offline, busy or has no free place",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "No decision was possible; send the same request again",
        },
    },
)
async def accept_rider_offer(
    rider_id: uuid.UUID,
    offer_id: uuid.UUID,
    rider: Annotated[Actor, Depends(limit_acceptances)],
    controller: Annotated[
        OfferAcceptanceController, Depends(get_offer_acceptance_controller)
    ],
) -> OfferAcceptanceResponse:
    """Accept an offer as the authenticated rider.

    The first valid acceptance gets the order; all other offers for it end.
    Repeating a successful request returns the same answer and changes nothing.
    """
    return await controller.accept_offer(rider, rider_id, offer_id)
