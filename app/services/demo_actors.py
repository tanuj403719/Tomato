"""The people and restaurants of a demonstration.

Every session gets its own three customers, three restaurants and three riders, as
ordinary rows of the database. Names and places are the same in each session, so that a
description such as "order at Urban Pizza House" fits for everybody. The IDs are
different, and so are the tokens.

Where everybody is, seen from the centre of the demonstration area:

- The restaurants are 1 km away, in three directions. So two of them are 1.7 km apart.
  A rider within 3 km of a restaurant gets its offers, and a rider in the middle can
  work for all three. That is what makes deliveries from different restaurants possible.
- The customers live 1.8 km away, between the restaurants.
"""

import math
import uuid
from dataclasses import dataclass

from app.models import Customer, Restaurant, Rider
from app.schemas.common import Location
from app.services.geo import move_location

RIDERS_PER_SESSION = 3
RIDER_CAPACITY = 3

_RESTAURANT_DISTANCE_KM = 1.0
_CUSTOMER_DISTANCE_KM = 1.8

# Name, address, and direction in degrees: 0 is north, 90 is east.
_RESTAURANTS = (
    ("Delhi Spice Kitchen", "Shop 12, North Market", 0),
    ("Urban Pizza House", "Shop 5, South East Plaza", 120),
    ("The Burger Junction", "Shop 8, South West Arcade", 240),
)
_CUSTOMERS = (
    ("Demo Customer 1", "Example address: Flat 21, North East Gardens", 60),
    ("Demo Customer 2", "Example address: House 7, South Avenue", 180),
    ("Demo Customer 3", "Example address: Flat 34, North West Towers", 300),
)


# Holds everybody who takes part in one demonstration.
@dataclass(frozen=True)
class DemoActors:
    """The actors of one session.

    Attributes:
        customers: People who order.
        restaurants: Restaurants that prepare the orders.
        riders: Riders who can deliver them.
    """

    customers: list[Customer]
    restaurants: list[Restaurant]
    riders: list[Rider]


# Prepares the actors of a new session.
def create_demo_actors(demo_session_id: uuid.UUID, center: Location) -> DemoActors:
    """Build the rows, without saving them.

    Args:
        demo_session_id: Session to which all of them belong.
        center: Middle of the demonstration area.

    Returns:
        The unsaved rows.
    """
    customers = []
    for name, address, degrees in _CUSTOMERS:
        home = move_location(center, _CUSTOMER_DISTANCE_KM, math.radians(degrees))
        customers.append(
            Customer(
                name=name,
                home_address=address,
                home_latitude=home.lat,
                home_longitude=home.lng,
                demo_session_id=demo_session_id,
            )
        )
    restaurants = []
    for name, address, degrees in _RESTAURANTS:
        place = move_location(center, _RESTAURANT_DISTANCE_KM, math.radians(degrees))
        restaurants.append(
            Restaurant(
                name=name,
                address=address,
                latitude=place.lat,
                longitude=place.lng,
                demo_session_id=demo_session_id,
            )
        )
    riders = [
        Rider(
            name=f"Demo Rider {number}",
            capacity=RIDER_CAPACITY,
            demo_session_id=demo_session_id,
        )
        for number in range(1, RIDERS_PER_SESSION + 1)
    ]
    return DemoActors(customers, restaurants, riders)
