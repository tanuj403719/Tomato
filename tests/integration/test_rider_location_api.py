"""Tests of POST /api/riders/{rider_id}/location."""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.main import create_app
from app.models import Rider
from app.models.enums import RiderAvailability
from tests.helpers import open_started_client
from tests.integration.order_api import TestActor, create_actors, make_actor
from tests.integration.rider_locations import (
    age_rider,
    make_repository,
    stored_riders,
)

pytestmark = pytest.mark.integration

LOCATION = {"lat": 28.61, "lng": 77.03}


# Creates a rider.
@pytest.fixture
async def rider(client: AsyncClient) -> TestActor:
    """Return a rider created through the API.

    Args:
        client: Client for the application.
    """
    return (await create_actors(client, "riders"))[0]


# Sends a location update.
async def send_location(
    client: AsyncClient,
    actor: TestActor,
    body: Any = LOCATION,
    rider_id: str | None = None,
) -> Response:
    """Report a location with an actor's token.

    Args:
        client: Client for the application.
        actor: Actor whose token is sent.
        body: Request body.
        rider_id: Rider in the URL; the actor itself when omitted.
    """
    # json.dumps writes NaN, which HTTPX itself would refuse to send.
    return await client.post(
        f"/api/riders/{rider_id or actor.id}/location",
        content=json.dumps(body),
        headers=actor.headers | {"Content-Type": "application/json"},
    )


# --- Storing locations ---


# Checks a rider's first update from start to finish.
async def test_first_location_is_stored(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    rider: TestActor,
) -> None:
    """The rider is online in Redis, and PostgreSQL is not changed."""
    rider_id = uuid.UUID(rider.id)
    async with AsyncSession(engine) as session:
        before = await session.get_one(Rider, rider_id)

    response = await send_location(client, rider)

    assert response.status_code == 200
    result = response.json()
    recorded_at = datetime.fromisoformat(result.pop("recorded_at"))
    assert result == {"rider_id": rider.id, **LOCATION}
    assert abs(recorded_at - datetime.now(UTC)) < timedelta(seconds=5)
    position = await make_repository(redis, settings).find(rider_id)
    # Redis rounds coordinates to less than a metre.
    assert position.latitude == pytest.approx(LOCATION["lat"], abs=1e-5)
    assert position.longitude == pytest.approx(LOCATION["lng"], abs=1e-5)
    assert position.last_seen_at == recorded_at
    assert position.is_online
    async with AsyncSession(engine) as session:
        after = await session.get_one(Rider, rider_id)
    assert after.updated_at == before.updated_at
    assert after.availability_status is RiderAvailability.OFFLINE


# Checks that a moving rider is in one place only.
async def test_new_location_replaces_the_old_one(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """After three updates there is one entry with the last position."""
    for lat in (28.61, 28.62, 28.63):
        response = await send_location(client, rider, {"lat": lat, "lng": 77.03})
        assert response.status_code == 200

    rider_id = uuid.UUID(rider.id)
    assert await stored_riders(redis, settings) == ({rider_id}, {rider_id})
    position = await make_repository(redis, settings).find(rider_id)
    assert position.latitude == pytest.approx(28.63, abs=1e-5)


# Checks the change from online to offline and back.
async def test_rider_goes_offline_and_returns(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """After 60 silent seconds a rider is offline, until the next update."""
    repository, rider_id = make_repository(redis, settings), uuid.UUID(rider.id)
    await send_location(client, rider)

    await age_rider(redis, settings, rider_id, 55)
    assert (await repository.find(rider_id)).is_online
    await age_rider(redis, settings, rider_id, 6)
    assert not (await repository.find(rider_id)).is_online

    await send_location(client, rider)
    assert (await repository.find(rider_id)).is_online


# Checks a rider whose old entry was already cleaned up.
async def test_rider_returns_after_cleanup(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """A removed rider is simply added again."""
    repository, rider_id = make_repository(redis, settings), uuid.UUID(rider.id)
    await send_location(client, rider)
    await age_rider(redis, settings, rider_id, 61)
    assert await repository.remove_stale(10) == 1
    assert await repository.find(rider_id) is None

    assert (await send_location(client, rider)).status_code == 200

    assert (await repository.find(rider_id)).is_online


# Checks simultaneous updates of one rider.
async def test_simultaneous_updates_stay_consistent(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """The result is exactly one of the updates, never a mixture of two."""
    # Latitude and longitude rise together, so a mixture would be noticed.
    updates = [{"lat": 10 + i, "lng": 20 + i} for i in range(20)]

    responses = await asyncio.gather(
        *(send_location(client, rider, update) for update in updates)
    )

    assert {response.status_code for response in responses} == {200}
    rider_id = uuid.UUID(rider.id)
    assert await stored_riders(redis, settings) == ({rider_id}, {rider_id})
    position = await make_repository(redis, settings).find(rider_id)
    assert position.longitude - position.latitude == pytest.approx(10, abs=1e-4)
    recorded = {datetime.fromisoformat(r.json()["recorded_at"]) for r in responses}
    assert position.last_seen_at in recorded


# Checks fields that are not part of our contract.
async def test_client_timestamp_is_ignored(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """A rider's own clock cannot make them look offline or online."""
    response = await send_location(
        client, rider, LOCATION | {"timestamp": "2020-01-01T00:00:00Z"}
    )

    assert response.status_code == 200
    position = await make_repository(redis, settings).find(uuid.UUID(rider.id))
    assert position.is_online


# --- Rejected requests ---


# Checks callers whose identity is not proven.
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Authorization": "Bearer not-a-token"}, id="garbage"),
        pytest.param(make_actor(ActorRole.RIDER, age=3600).headers, id="expired"),
    ],
)
async def test_valid_token_is_required(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    """The answer is 401 before anything else is checked."""
    response = await client.post(
        f"/api/riders/{uuid.uuid4()}/location", json=LOCATION, headers=headers
    )

    assert response.status_code == 401


# Checks callers who may not update this rider.
async def test_only_the_rider_can_update_the_location(
    client: AsyncClient, redis: Redis, settings: Settings, rider: TestActor
) -> None:
    """Other riders and other roles get 403, even with a matching ID."""
    [other_rider] = await create_actors(client, "riders")
    [customer] = await create_actors(client, "customers")
    [restaurant] = await create_actors(client, "restaurants")
    impostor = make_actor(ActorRole.CUSTOMER, rider.id)

    for actor in (other_rider, customer, restaurant, impostor):
        response = await send_location(client, actor, rider_id=rider.id)
        assert response.status_code == 403

    assert await stored_riders(redis, settings) == (set(), set())


# Checks a valid token of a rider who does not exist.
async def test_unknown_rider_is_rejected(
    client: AsyncClient, redis: Redis, settings: Settings
) -> None:
    """The answer is 404 and nothing is stored."""
    response = await send_location(client, make_actor(ActorRole.RIDER))

    assert response.status_code == 404
    assert response.json() == {"detail": "Rider not found"}
    assert await stored_riders(redis, settings) == (set(), set())


# Checks requests with invalid content.
@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"lat": 90, "lng": 0}, "lat"),
        # Valid on a globe, but beyond the map that Redis uses.
        ({"lat": 85.06, "lng": 0}, "lat"),
        ({"lat": -85.06, "lng": 0}, "lat"),
        ({"lat": 0, "lng": 180.1}, "lng"),
        ({"lat": 0, "lng": -180.1}, "lng"),
        ({"lat": float("nan"), "lng": 0}, "lat"),
        ({"lat": 0, "lng": float("inf")}, "lng"),
        ({"lat": "28.61", "lng": 0}, "lat"),
        ({"lat": True, "lng": 0}, "lat"),
        ({"lat": 0}, "lng"),
        ({"lat": 0, "lng": None}, "lng"),
        ([28.61, 77.03], "body"),
    ],
)
async def test_invalid_locations_are_rejected(
    client: AsyncClient,
    redis: Redis,
    settings: Settings,
    rider: TestActor,
    body: Any,
    field: str,
) -> None:
    """The answer names the field and nothing is stored."""
    response = await send_location(client, rider, body)

    assert response.status_code == 422
    assert [error["loc"][-1] for error in response.json()["detail"]] == [field]
    assert await stored_riders(redis, settings) == (set(), set())


# Checks the largest coordinates that Redis accepts.
@pytest.mark.parametrize(
    ("lat", "lng"), [(85.05112878, 180), (-85.05112878, -180), (0, 0)]
)
async def test_extreme_locations_are_accepted(
    client: AsyncClient, rider: TestActor, lat: float, lng: float
) -> None:
    """Our limits match those of Redis, so none of these causes an error."""
    response = await send_location(client, rider, {"lat": lat, "lng": lng})

    assert response.status_code == 200


# Checks a URL without a valid ID.
async def test_malformed_rider_id_is_rejected(
    client: AsyncClient, rider: TestActor
) -> None:
    """Something that is not a UUID is 422."""
    assert (await send_location(client, rider, rider_id="42")).status_code == 422


# --- Failures ---


# Checks that a stopped Redis is reported honestly.
async def test_stopped_redis_gives_503(
    settings: Settings, client: AsyncClient, rider: TestActor, unused_tcp_port: int
) -> None:
    """The rider is told to try again and sees no internal details."""
    broken = settings.model_copy(
        update={"redis_url": SecretStr(f"redis://127.0.0.1:{unused_tcp_port}/0")}
    )

    async with open_started_client(create_app(broken)) as broken_client:
        response = await send_location(broken_client, rider)

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Service temporarily unavailable, please try again"
    }


# Checks that a frozen Redis cannot block riders forever.
async def test_frozen_redis_gives_503_after_the_timeout(
    settings: Settings, client: AsyncClient, rider: TestActor
) -> None:
    """A server that accepts connections but never answers causes a timeout."""
    release = asyncio.Event()

    # Accepts a connection but stays silent.
    async def stay_silent(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Hold the connection open until the test ends.

        Args:
            _reader: Incoming data, ignored.
            writer: Connection to close at the end.
        """
        await release.wait()
        writer.close()

    server = await asyncio.start_server(stay_silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    frozen = settings.model_copy(
        update={
            "redis_url": SecretStr(f"redis://127.0.0.1:{port}/0"),
            "redis_timeout_seconds": 0.2,
        }
    )

    try:
        async with open_started_client(create_app(frozen)) as frozen_client:
            async with asyncio.timeout(2):
                response = await send_location(frozen_client, rider)
    finally:
        release.set()
        server.close()

    assert response.status_code == 503


# Checks that known riders do not depend on PostgreSQL.
async def test_known_riders_need_no_database(
    settings: Settings, client: AsyncClient, rider: TestActor, unused_tcp_port: int
) -> None:
    """After the first update, others work even while PostgreSQL is down."""
    assert (await send_location(client, rider)).status_code == 200
    url = f"postgresql+asyncpg://user@127.0.0.1:{unused_tcp_port}/db"
    without_database = settings.model_copy(update={"database_url": SecretStr(url)})

    async with open_started_client(create_app(without_database)) as other_client:
        response = await send_location(other_client, rider)

    assert response.status_code == 200


# --- Privacy and documentation ---


# Checks what ends up in the logs.
async def test_locations_and_tokens_are_not_logged(
    client: AsyncClient, rider: TestActor, caplog: pytest.LogCaptureFixture
) -> None:
    """Where a rider is stays private."""
    with caplog.at_level(logging.DEBUG):
        response = await send_location(client, rider, {"lat": 12.34567, "lng": 65.4321})
        assert response.status_code == 200

    output = "".join(str(vars(record)) for record in caplog.records)
    for private in ("12.34567", "65.4321", rider.token):
        assert private not in output


# Checks the public documentation.
async def test_location_endpoint_is_documented(client: AsyncClient) -> None:
    """Swagger UI shows the token requirement and every response."""
    schema = (await client.get("/openapi.json")).json()

    operation = schema["paths"]["/api/riders/{rider_id}/location"]["post"]
    assert operation["security"]
    assert operation["responses"].keys() == {"200", "401", "403", "404", "422", "503"}
