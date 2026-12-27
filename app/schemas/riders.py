"""Request and response formats of the rider API."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field

from app.models import RiderOffer
from app.models.enums import OfferStatus
from app.schemas.common import Location, Longitude

# Redis GEO uses the Web Mercator map, which ends at this latitude, north of
# every road.
MAX_LATITUDE = 85.05112878

RiderLatitude = Annotated[
    float,
    Field(strict=True, ge=-MAX_LATITUDE, le=MAX_LATITUDE, allow_inf_nan=False),
]


# Describes where a rider is now.
class RiderLocationRequest(BaseModel):
    """A location update.

    Unknown fields, including a timestamp, are ignored: the server decides
    when an update arrived.
    """

    model_config = ConfigDict(
        json_schema_extra={"example": {"lat": 28.61, "lng": 77.03}}
    )

    lat: RiderLatitude
    lng: Longitude


# Confirms a stored location.
class RiderLocationResponse(BaseModel):
    """The location that was stored, and when."""

    rider_id: uuid.UUID
    lat: float
    lng: float
    recorded_at: datetime = Field(description="Time according to the server")


# Tells a rider how the system sees them.
class RiderStatusResponse(BaseModel):
    """A rider's capacity and presence, as dispatch sees them."""

    id: uuid.UUID
    name: str
    capacity: int = Field(description="Most orders the rider may carry at once")
    active_orders: int = Field(description="Assigned orders that are not delivered")
    is_online: bool = Field(
        description="Whether a location arrived within the last 60 seconds"
    )
    location: Location | None = Field(description="Last known position, may be old")
    last_seen_at: datetime | None = Field(description="Time of that position")


# Tells a rider where the food is.
class PickupPoint(BaseModel):
    """The restaurant of an offered order."""

    name: str
    address: str
    location: Location


# Describes an order that a rider may accept.
class RiderOfferResponse(BaseModel):
    """An offer that is still valid.

    It does not contain the customer's address. The rider does not need it before
    the order is theirs.
    """

    offer_id: uuid.UUID
    order_id: uuid.UUID
    offered_at: datetime
    expires_at: datetime = Field(description="The offer ends at this time")
    restaurant: PickupPoint

    # Translates a database row into the public format.
    @classmethod
    def from_offer(cls, offer: RiderOffer) -> Self:
        """Build the response for an offer.

        Args:
            offer: Offer that was loaded with its order and restaurant.

        Returns:
            The offer as shown to its rider.
        """
        restaurant = offer.order.restaurant
        return cls(
            offer_id=offer.id,
            order_id=offer.order_id,
            offered_at=offer.offered_at,
            expires_at=offer.expires_at,
            restaurant=PickupPoint(
                name=restaurant.name,
                address=restaurant.address,
                location=Location(lat=restaurant.latitude, lng=restaurant.longitude),
            ),
        )


# Confirms that a rider got an order.
class OfferAcceptanceResponse(BaseModel):
    """The offer that was accepted. A repeated request gets the same answer."""

    offer_id: uuid.UUID
    order_id: uuid.UUID
    rider_id: uuid.UUID
    status: OfferStatus

    # Translates a database row into the public format.
    @classmethod
    def from_offer(cls, offer: RiderOffer) -> Self:
        """Build the response for an accepted offer.

        Args:
            offer: Offer that won its order.

        Returns:
            The result as shown to the rider.
        """
        return cls(
            offer_id=offer.id,
            order_id=offer.order_id,
            rider_id=offer.rider_id,
            status=offer.status,
        )
