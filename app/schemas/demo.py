"""Request and response formats of the demonstration."""

import uuid

from pydantic import BaseModel, Field, SecretStr

from app.models import Restaurant
from app.schemas.common import Location


# Describes the request for a new demo session.
class StartDemoRequest(BaseModel):
    """What a visitor must know to start the demonstration."""

    # SecretStr keeps the code out of logs and error messages.
    access_code: SecretStr = Field(max_length=200)


# Describes an actor whom the visitor may play.
class DemoActor(BaseModel):
    """An actor's ID and a short-lived token for the ordinary API."""

    id: uuid.UUID
    token: str


# Describes a customer whom the visitor may play.
class DemoCustomer(DemoActor):
    """A customer with what the customer portal needs to offer a choice."""

    name: str
    address: str = Field(description="Suggestion for the order form")
    location: Location


# Describes a restaurant that the visitor may play.
class DemoRestaurant(DemoActor):
    """A restaurant with what the restaurant portal needs to offer a choice."""

    name: str


# Describes a rider whom the visitor may play.
class DemoRider(DemoActor):
    """A rider with what the rider portal needs to offer a choice."""

    name: str
    capacity: int = Field(description="Most orders the rider may carry at once")


# Describes a running demo session.
class DemoSessionResponse(BaseModel):
    """Everything the website needs for its portals.

    The secret of the session is not included. It travels only in the cookie, which
    JavaScript cannot read.
    """

    id: uuid.UUID = Field(description="Names the session, but grants no access")
    # Durations instead of dates, because the visitor's clock may be wrong.
    expires_in_seconds: int
    tokens_expire_in_seconds: int = Field(
        description="Read the session again before, to receive new tokens"
    )
    customers: list[DemoCustomer] = Field(
        description="Each with a token of their own, which works for nobody else"
    )
    restaurants: list[DemoRestaurant]
    riders: list[DemoRider]
    location: Location = Field(description="Centre of the demonstration area")


# Describes whether there is a demo session.
class DemoSessionStatusResponse(BaseModel):
    """The visitor's session, or null.

    Having no session is normal for a new visitor, so it is not an error.
    """

    session: DemoSessionResponse | None


# Describes a restaurant to a customer.
class RestaurantResponse(BaseModel):
    """The public details of a restaurant."""

    id: uuid.UUID
    name: str
    address: str
    latitude: float
    longitude: float

    # Translates a database row into the public format.
    @classmethod
    def from_restaurant(cls, restaurant: Restaurant) -> "RestaurantResponse":
        """Build the description of a restaurant.

        Args:
            restaurant: Loaded restaurant.

        Returns:
            The description, without any internal field.
        """
        return cls(
            id=restaurant.id,
            name=restaurant.name,
            address=restaurant.address,
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
        )


# Describes the restaurants of a demonstration.
class RestaurantListResponse(BaseModel):
    """Restaurants where the visitor can order."""

    restaurants: list[RestaurantResponse]
