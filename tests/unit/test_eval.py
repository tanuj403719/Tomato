"""Tests of the evaluator tools that need no database."""

import math

import pytest

from app.core.config import Settings
from app.main import create_app
from app.schemas.common import Location
from app.services.eval import random_location_near
from tests.helpers import open_client


# Measures the distance between two points on the globe.
def distance_km(first: Location, second: Location) -> float:
    """Return the great-circle distance using the haversine formula.

    Args:
        first: One point.
        second: Another point.
    """
    lat1, lng1, lat2, lng2 = map(
        math.radians, (first.lat, first.lng, second.lat, second.lng)
    )
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(a))


# Checks where restaurants can end up.
@pytest.mark.parametrize(
    ("lat", "lng"), [(28.61, 77.03), (0, 0), (-60, 180), (60, -180)]
)
def test_random_locations_stay_near(lat: float, lng: float) -> None:
    """Points are close and spread out, even across the 180th meridian."""
    center = Location(lat=lat, lng=lng)

    distances = [
        distance_km(center, random_location_near(center, radius_km=3))
        for _ in range(500)
    ]

    # A small margin allows for the simplified shape of the Earth.
    assert max(distances) <= 3 * 1.01
    # Three quarters of a circle's area lie beyond half of its radius.
    assert sum(distance > 1.5 for distance in distances) > 250


# Checks the places where longitude loses its meaning.
@pytest.mark.parametrize("lat", [90, -90])
def test_random_locations_at_the_poles_are_valid(lat: float) -> None:
    """Location would raise an error for coordinates outside the globe."""
    for _ in range(100):
        random_location_near(Location(lat=lat, lng=0), radius_km=3)


# Checks that the evaluator API must be switched on.
async def test_eval_api_is_off_by_default(unreachable_settings: Settings) -> None:
    """Without the setting, the endpoint does not exist."""
    assert unreachable_settings.eval_api_enabled is False

    async with open_client(create_app(unreachable_settings)) as client:
        response = await client.post("/api/eval/actors", json={})
        schema = (await client.get("/openapi.json")).json()

    assert response.status_code == 404
    assert "/api/eval/actors" not in schema["paths"]
