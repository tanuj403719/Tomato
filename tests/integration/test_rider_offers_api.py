"""Tests of GET /api/riders/{rider_id}/offers."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import ActorRole
from app.models import Order, RiderOffer
from app.models.enums import DispatchStatus, OfferStatus
from tests.integration.dispatch import add_ready_order, load_offers, load_order
from tests.integration.order_api import TestActor, create_actors, make_actor

pytestmark = pytest.mark.integration


# Creates a rider.
@pytest.fixture
async def rider(client: AsyncClient) -> TestActor:
    """Return a rider created through the API.

    Args:
        client: Client for the application.
    """
    return (await create_actors(client, "riders"))[0]


# Requests the offers of a rider.
async def get_offers(
    client: AsyncClient, actor: TestActor, rider_id: str | None = None
) -> Response:
    """Send the request with an actor's token.

    Args:
        client: Client for the application.
        actor: Actor whose token is sent.
        rider_id: Rider in the URL; the actor itself when omitted.
    """
    return await client.get(
        f"/api/riders/{rider_id or actor.id}/offers", headers=actor.headers
    )


# Offers a new order to a rider.
async def add_offer(
    engine: AsyncEngine,
    rider: TestActor,
    seconds_left: float = 30,
    status: OfferStatus = OfferStatus.PENDING,
) -> RiderOffer:
    """Save an offer.

    Args:
        engine: Engine connected to the test database.
        rider: Rider who is asked.
        seconds_left: Time until the offer ends. Negative if it has ended.
        status: Stored status.
    """
    message = await add_ready_order(
        engine, dispatch_status=DispatchStatus.OFFER_PENDING
    )
    now = datetime.now(UTC)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        offer = RiderOffer(
            order_id=message.order_id,
            rider_id=uuid.UUID(rider.id),
            status=status,
            offered_at=now - timedelta(minutes=1),
            expires_at=now + timedelta(seconds=seconds_left),
        )
        session.add(offer)
        await session.commit()
        return offer


# --- What a rider sees ---


# Checks the complete response.
async def test_rider_sees_own_offers(
    client: AsyncClient, engine: AsyncEngine, rider: TestActor
) -> None:
    """Two offers appear, the more urgent one first, without private data."""
    [other] = await create_actors(client, "riders")
    later = await add_offer(engine, rider, 25)
    sooner = await add_offer(engine, rider, 10)
    await add_offer(engine, other)

    response = await get_offers(client, rider)

    assert response.status_code == 200
    first, second = response.json()
    assert (first["offer_id"], second["offer_id"]) == (str(sooner.id), str(later.id))
    assert datetime.fromisoformat(first.pop("offered_at")) == sooner.offered_at
    assert datetime.fromisoformat(first.pop("expires_at")) == sooner.expires_at
    assert first == {
        "offer_id": str(sooner.id),
        "order_id": str(sooner.order_id),
        "restaurant": {
            "name": "Test Kitchen",
            "address": "1 Test Street",
            "location": {"lat": 28.61, "lng": 77.03},
        },
    }
    order = await load_order(engine, sooner.order_id)
    assert order.delivery_address not in response.text


# Checks a rider without offers.
async def test_no_offers_is_an_empty_list(
    client: AsyncClient, rider: TestActor
) -> None:
    """This is normal and not an error, also for a rider who is unknown."""
    for actor in (rider, make_actor(ActorRole.RIDER)):
        response = await get_offers(client, actor)
        assert (response.status_code, response.json()) == (200, [])


# Checks offers that cannot be accepted.
async def test_unusable_offers_are_hidden(
    client: AsyncClient, engine: AsyncEngine, rider: TestActor
) -> None:
    """Ended offers and offers of assigned orders are left out."""
    # No worker has looked at this one yet, so it is still stored as PENDING.
    overdue = await add_offer(engine, rider, -1)
    await add_offer(engine, rider, 30, OfferStatus.EXPIRED)
    await add_offer(engine, rider, 30, OfferStatus.CANCELLED)
    taken = await add_offer(engine, rider)
    [winner] = await create_actors(client, "riders")
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id == taken.order_id)
            .values(
                rider_id=uuid.UUID(winner.id), dispatch_status=DispatchStatus.ASSIGNED
            )
        )

    response = await get_offers(client, rider)

    assert (response.status_code, response.json()) == (200, [])
    [unchanged] = await load_offers(engine, overdue.order_id)
    assert unchanged.status is OfferStatus.PENDING


# Checks that looking changes nothing.
async def test_reading_has_no_side_effects(
    client: AsyncClient, engine: AsyncEngine, rider: TestActor
) -> None:
    """Deadline, offer and order are the same after several requests."""
    offer = await add_offer(engine, rider)
    order = await load_order(engine, offer.order_id)

    bodies = [(await get_offers(client, rider)).json() for _ in range(3)]

    assert bodies[0] == bodies[1] == bodies[2]
    [after] = await load_offers(engine, offer.order_id)
    assert (after.status, after.expires_at) == (offer.status, offer.expires_at)
    order_after = await load_order(engine, offer.order_id)
    assert order_after.updated_at == order.updated_at
    assert order_after.rider_id is None


# --- Access ---


# Checks tokens of other kinds of actors.
@pytest.mark.parametrize("role", [ActorRole.CUSTOMER, ActorRole.RESTAURANT])
async def test_other_roles_are_rejected(
    client: AsyncClient, rider: TestActor, role: ActorRole
) -> None:
    """Only riders have offers, even if the ID in the token is a rider's."""
    response = await get_offers(client, make_actor(role, rider.id))

    assert response.status_code == 403


# Checks a rider who asks for someone else's offers.
async def test_other_riders_are_rejected(
    client: AsyncClient, engine: AsyncEngine, rider: TestActor
) -> None:
    """The answer reveals nothing about the other rider."""
    [curious] = await create_actors(client, "riders")
    await add_offer(engine, rider)

    answers = [
        await get_offers(client, curious, rider_id)
        for rider_id in (rider.id, str(uuid.uuid4()))
    ]

    for response in answers:
        assert response.status_code == 403
        assert response.json() == {"detail": "You can only see your own offers"}


# Checks requests without a usable token.
@pytest.mark.parametrize("problem", ["missing", "garbage", "expired", "foreign"])
async def test_invalid_authentication_is_rejected(
    client: AsyncClient, rider: TestActor, problem: str
) -> None:
    """The API answers 401 and names the expected scheme."""
    headers = {
        "missing": {},
        "garbage": {"Authorization": "Bearer nonsense"},
        "expired": make_actor(ActorRole.RIDER, rider.id, age=120).headers,
        "foreign": make_actor(
            ActorRole.RIDER, rider.id, secret="another-secret-for-signing-tokens"
        ).headers,
    }[problem]

    response = await client.get(f"/api/riders/{rider.id}/offers", headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


# Checks a URL that is no rider ID.
async def test_malformed_rider_id_is_rejected(
    client: AsyncClient, rider: TestActor
) -> None:
    """The API answers 422, as for every malformed value."""
    assert (await get_offers(client, rider, "abc")).status_code == 422
