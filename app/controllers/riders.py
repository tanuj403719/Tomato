"""Handling of rider requests."""

import uuid

from app.core.security import Actor
from app.schemas.common import Location
from app.schemas.riders import (
    OfferAcceptanceResponse,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOfferResponse,
    RiderStatusResponse,
)
from app.services.offer_acceptance import OfferAcceptanceService
from app.services.rider_locations import RiderLocationService
from app.services.rider_offers import RiderOfferService


# Turns rider requests into calls to the location service.
class RiderController:
    """Handles requests sent by riders."""

    # Stores the service.
    def __init__(self, service: RiderLocationService) -> None:
        """Create the controller.

        Args:
            service: Service that stores rider locations.
        """
        self._service = service

    # Handles one location update.
    async def update_location(
        self, rider: Actor, rider_id: uuid.UUID, request: RiderLocationRequest
    ) -> RiderLocationResponse:
        """Store a rider's location.

        Args:
            rider: The authenticated rider.
            rider_id: Rider from the URL.
            request: Validated request body.

        Returns:
            The stored location and its time.
        """
        recorded_at = await self._service.update_location(
            rider, rider_id, request.lat, request.lng
        )
        return RiderLocationResponse(
            rider_id=rider_id,
            lat=request.lat,
            lng=request.lng,
            recorded_at=recorded_at,
        )

    # Handles one request of a rider about themselves.
    async def get_status(
        self, rider: Actor, rider_id: uuid.UUID
    ) -> RiderStatusResponse:
        """Return a rider's capacity and presence.

        Args:
            rider: The authenticated rider.
            rider_id: Rider from the URL.

        Returns:
            The response body.
        """
        status = await self._service.get_status(rider, rider_id)
        position = status.position
        return RiderStatusResponse(
            id=status.rider.id,
            name=status.rider.name,
            capacity=status.rider.capacity,
            active_orders=status.active_orders,
            is_online=position is not None and position.is_online,
            location=position
            and Location(lat=position.latitude, lng=position.longitude),
            last_seen_at=position and position.last_seen_at,
        )


# Turns requests about offers into calls to the offer service.
class RiderOfferController:
    """Handles requests of riders who look at their offers."""

    # Stores the service.
    def __init__(self, service: RiderOfferService) -> None:
        """Create the controller.

        Args:
            service: Service that reads offers.
        """
        self._service = service

    # Handles one request to list offers.
    async def list_offers(
        self, rider: Actor, rider_id: uuid.UUID
    ) -> list[RiderOfferResponse]:
        """Return a rider's valid offers.

        Args:
            rider: The authenticated rider.
            rider_id: Rider from the URL.

        Returns:
            The response body, which may be an empty list.
        """
        offers = await self._service.list_active_offers(rider, rider_id)
        return [RiderOfferResponse.from_offer(offer) for offer in offers]


# Turns acceptances into calls to the acceptance service.
class OfferAcceptanceController:
    """Handles requests of riders who accept an offer."""

    # Stores the service.
    def __init__(self, service: OfferAcceptanceService) -> None:
        """Create the controller.

        Args:
            service: Service that assigns orders.
        """
        self._service = service

    # Handles one acceptance.
    async def accept_offer(
        self, rider: Actor, rider_id: uuid.UUID, offer_id: uuid.UUID
    ) -> OfferAcceptanceResponse:
        """Accept an offer for a rider.

        Args:
            rider: The authenticated rider.
            rider_id: Rider from the URL.
            offer_id: Offer from the URL.

        Returns:
            The response body.
        """
        offer = await self._service.accept_offer(rider, rider_id, offer_id)
        return OfferAcceptanceResponse.from_offer(offer)
