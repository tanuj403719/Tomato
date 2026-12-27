"""Tests of the evaluator tools that need no database."""

import pytest

from app.core.config import Settings
from app.main import create_app
from app.schemas.common import Location
from app.services.eval import random_location_near
from tests.helpers import distance_km, open_client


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
