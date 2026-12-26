"""Tests of POST /api/eval/actors."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import Actor, ActorRole, verify_access_token
from app.models import Customer, Restaurant, Rider
from app.models.enums import RiderAvailability
from app.services import eval as eval_service
from tests.integration.conftest import JWT_SECRET
from tests.integration.order_api import ACTORS_PATH, actors_body, count_all

pytestmark = pytest.mark.integration

MODELS = {"riders": Rider, "restaurants": Restaurant, "customers": Customer}
ROLES = {
    "riders": ActorRole.RIDER,
    "restaurants": ActorRole.RESTAURANT,
    "customers": ActorRole.CUSTOMER,
}


# Loads rows by their IDs.
async def load(engine: AsyncEngine, model: type, ids: list[str]) -> list[Any]:
    """Return the committed rows with the given IDs.

    Args:
        engine: Engine connected to the test database.
        model: Model to load.
        ids: Primary keys as text.
    """
    async with AsyncSession(engine) as session:
        return list(
            await session.scalars(
                select(model).where(model.id.in_([uuid.UUID(item) for item in ids]))
            )
        )


# Checks the request from the assignment from start to finish.
async def test_creates_the_requested_actors(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Every actor is saved and has a unique ID and a token of its own."""
    counts = {"riders": 10, "restaurants": 5, "customers": 20}

    response = await client.post(ACTORS_PATH, json=actors_body(**counts))

    assert response.status_code == 201
    result = response.json()
    assert {kind: len(result[kind]) for kind in result} == counts
    all_ids = [actor["id"] for kind in result for actor in result[kind]]
    assert len(set(all_ids)) == 35
    for kind, model in MODELS.items():
        ids = [actor["id"] for actor in result[kind]]
        assert len(await load(engine, model, ids)) == counts[kind]
        for actor in result[kind]:
            token = verify_access_token(actor["token"], SecretStr(JWT_SECRET))
            assert token.actor == Actor(
                id=uuid.UUID(actor["id"]), role=ROLES[kind]
            )


# Checks the capacity of new riders.
@pytest.mark.parametrize("capacity", [1, 2, 3])
async def test_rider_capacity_is_saved_and_returned(
    client: AsyncClient, engine: AsyncEngine, capacity: int
) -> None:
    """All riders get the requested capacity and start offline."""
    response = await client.post(
        ACTORS_PATH, json=actors_body(riders=2, rider_capacity=capacity)
    )

    riders = response.json()["riders"]
    assert [rider["capacity"] for rider in riders] == [capacity] * 2
    saved = await load(engine, Rider, [rider["id"] for rider in riders])
    assert [rider.capacity for rider in saved] == [capacity] * 2
    assert {rider.availability_status for rider in saved} == {RiderAvailability.OFFLINE}


# Checks that the capacity can be left out.
async def test_rider_capacity_defaults_to_three(client: AsyncClient) -> None:
    """The default is the same as in the database."""
    body = actors_body()
    del body["rider_capacity"]

    response = await client.post(ACTORS_PATH, json=body)

    assert response.json()["riders"][0]["capacity"] == 3


# Checks where restaurants are created.
async def test_restaurants_are_near_the_requested_point(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Pickup points are close to the requested one but not identical."""
    response = await client.post(ACTORS_PATH, json=actors_body(restaurants=5))

    ids = [actor["id"] for actor in response.json()["restaurants"]]
    saved = await load(engine, Restaurant, ids)
    # 0.04 degrees is a little more than 3 km in both directions here.
    assert all(abs(item.latitude - 28.61) < 0.04 for item in saved)
    assert all(abs(item.longitude - 77.03) < 0.04 for item in saved)
    assert len({(item.latitude, item.longitude) for item in saved}) == 5


# Checks requests that must not create anything.
@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"riders": -1}, "riders"),
        ({"customers": 10_001}, "customers"),
        ({"restaurants": 2.5}, "restaurants"),
        ({"restaurants": True}, "restaurants"),
        ({"riders": None}, "riders"),
        ({"rider_capacity": 0}, "rider_capacity"),
        ({"rider_capacity": 4}, "rider_capacity"),
        ({"near": {"lat": 90.1, "lng": 0}}, "lat"),
        ({"near": {"lat": 0, "lng": -180.1}}, "lng"),
        ({"near": {"lat": 0}}, "lng"),
    ],
)
async def test_invalid_requests_are_rejected(
    client: AsyncClient, engine: AsyncEngine, overrides: dict[str, Any], field: str
) -> None:
    """The answer names the invalid field and no actor is saved."""
    before = [await count_all(engine, model) for model in MODELS.values()]

    response = await client.post(ACTORS_PATH, json=actors_body(**overrides))

    assert response.status_code == 422
    assert [error["loc"][-1] for error in response.json()["detail"]] == [field]
    assert [await count_all(engine, model) for model in MODELS.values()] == before


# Checks that a batch is saved completely or not at all.
async def test_failure_rolls_back_the_whole_batch(
    client: AsyncClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the last token cannot be created, no actor remains."""
    create_token = eval_service.create_access_token
    remaining = 2

    # Stands in for an unexpected error near the end of the batch.
    def fail_on_third(*args: Any, **kwargs: Any) -> str:
        """Create two tokens, then raise an error.

        Raises:
            RuntimeError: On the third call.
        """
        nonlocal remaining
        if remaining == 0:
            raise RuntimeError("simulated failure")
        remaining -= 1
        return create_token(*args, **kwargs)

    monkeypatch.setattr(eval_service, "create_access_token", fail_on_third)
    before = [await count_all(engine, model) for model in MODELS.values()]

    with pytest.raises(RuntimeError, match="simulated failure"):
        await client.post(ACTORS_PATH, json=actors_body())

    assert [await count_all(engine, model) for model in MODELS.values()] == before
