"""Tests of POST /api/riders/{rider_id}/offers/{offer_id}/accept.

Simultaneous requests are tested in ``test_offer_acceptance_races.py``.
"""

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete, func, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.main import create_app
from app.models import DispatchJob, Order, Rider, RiderOffer
from app.models.enums import (
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    RiderAvailability,
)
from app.repositories.dispatch_jobs import DispatchJobRepository
from tests.helpers import open_started_client
from tests.integration.acceptance import (
    accept,
    count_active_orders,
    load_state,
    offer_order,
)
from tests.integration.dispatch import (
    load_job,
    load_offers,
    load_order,
    pass_time,
)
from tests.integration.factories import cancelled_and_refunded
from tests.integration.network import open_proxy
from tests.integration.order_api import load_history, make_actor
from tests.integration.rider_locations import add_orders, add_riders, age_rider
from tests.integration.workers import through_proxy

pytestmark = pytest.mark.integration

TRY_AGAIN = {"detail": "Service temporarily unavailable, please try again"}

# Creates online riders one km away: add(count, capacity=...)
AddRiders = Callable[..., Awaitable[list[uuid.UUID]]]


# Provides a client that sees unexpected errors as a rider would.
@pytest.fixture
async def outside_client(settings: Settings) -> AsyncIterator[AsyncClient]:
    """Yield a client that gets status 500 instead of the raised error.

    Args:
        settings: Settings of the application under test.
    """
    app = create_app(settings)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as http_client,
    ):
        yield http_client


# Shortens the creation of riders.
@pytest.fixture
def add(engine: AsyncEngine, redis: Redis, settings: Settings) -> AddRiders:
    """Return a function that creates online riders.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the current test.
    """

    # Creates riders with the same values.
    async def add_online_riders(count: int = 1, **values: Any) -> list[uuid.UUID]:
        """Save riders and their positions.

        Args:
            count: How many riders.
            **values: Rider values that replace the defaults.
        """
        return await add_riders(engine, redis, settings, [1.0] * count, **values)

    return add_online_riders


# Changes one row directly.
async def change(
    engine: AsyncEngine, model: type, row_id: uuid.UUID, **values: Any
) -> None:
    """Update a row by its ID.

    Args:
        engine: Engine connected to the test database.
        model: Model of the row.
        row_id: Row to change.
        **values: New column values.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(update(model).where(model.id == row_id).values(values))


# --- A successful acceptance ---


# Checks every change that belongs together.
async def test_first_acceptance_assigns_the_order(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Offer, order, competitors and job change; the food is still READY."""
    winner, second, third = await add(3)
    order_id, [offer_id, *_] = await offer_order(engine, [winner, second, third])

    response = await accept(client, winner, offer_id)

    assert response.status_code == 200
    assert response.json() == {
        "offer_id": str(offer_id),
        "order_id": str(order_id),
        "rider_id": str(winner),
        "status": "ACCEPTED",
    }
    order = await load_order(engine, order_id)
    assert (order.rider_id, order.current_status, order.dispatch_status) == (
        winner,
        OrderStatus.READY,
        DispatchStatus.ASSIGNED,
    )
    offers = {offer.rider_id: offer for offer in await load_offers(engine, order_id)}
    assert {rider: offer.status for rider, offer in offers.items()} == {
        winner: OfferStatus.ACCEPTED,
        second: OfferStatus.CANCELLED,
        third: OfferStatus.CANCELLED,
    }
    assert offers[winner].responded_at is not None
    assert offers[second].responded_at is None
    job = await load_job(engine, order_id)
    assert job.finished_at is not None
    assert job.claim_token is None
    # The status history is about the food, which has not moved.
    assert await load_history(engine, order_id) == []


# Checks that a finished job is really over.
async def test_finished_job_is_never_claimed(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Even after its due time, no worker receives the job."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    await accept(client, rider, offer_id)
    await pass_time(engine, order_id, 3600)

    async with AsyncSession(engine) as session, session.begin():
        jobs = await DispatchJobRepository(session).claim(
            uuid.uuid4(), 1000, func.make_interval(0, 0, 0, 0, 0, 0, 30)
        )
        await session.rollback()

    assert order_id not in [job.order_id for job in jobs]


# Checks that other data stays as it is.
async def test_history_and_other_orders_are_unchanged(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Ended offers keep their status, and other orders keep their offers."""
    winner, loser = await add(2)
    order_id, [offer_id, _] = await offer_order(engine, [winner, loser])
    other_order_id, _ = await offer_order(engine, [winner, loser])
    async with AsyncSession(engine) as session, session.begin():
        for status in (OfferStatus.EXPIRED, OfferStatus.CANCELLED):
            session.add(
                RiderOffer(
                    order_id=order_id,
                    rider_id=loser,
                    status=status,
                    offered_at=func.now() - text("interval '10 minutes'"),
                    expires_at=func.now() - text("interval '9 minutes'"),
                )
            )
        rejected = RiderOffer(
            order_id=order_id,
            rider_id=loser,
            status=OfferStatus.REJECTED,
            offered_at=func.now() - text("interval '8 minutes'"),
            expires_at=func.now() - text("interval '7 minutes'"),
            responded_at=func.now() - text("interval '7 minutes'"),
        )
        session.add(rejected)
    before = await load_state(engine, order_id)
    other_before = await load_state(engine, other_order_id)

    assert (await accept(client, winner, offer_id)).status_code == 200

    after = await load_state(engine, order_id)
    ended = {
        key: value
        for key, value in before["offers"].items()
        if value[1] is not OfferStatus.PENDING
    }
    assert len(ended) == 3
    assert ended.items() <= after["offers"].items()
    assert len(after["offers"]) == len(before["offers"])
    assert await load_state(engine, other_order_id) == other_before


# Checks a competitor whose time was over already.
async def test_overdue_competitor_expires_instead_of_being_cancelled(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """The stored status tells what really happened."""
    winner, late = await add(2)
    order_id, [offer_id, late_offer_id] = await offer_order(engine, [winner, late])
    await change(
        engine,
        RiderOffer,
        late_offer_id,
        expires_at=func.now() - text("interval '1 second'"),
    )

    await accept(client, winner, offer_id)

    offers = (await load_state(engine, order_id))["offers"]
    assert offers[late_offer_id][1] is OfferStatus.EXPIRED


# --- Repeating a successful request ---


# Checks a rider whose first answer was lost.
async def test_repeated_acceptance_changes_nothing(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Same answer, no second place used, no time changed."""
    [rider] = await add(capacity=2)
    order_id, [offer_id] = await offer_order(engine, [rider])
    first = await accept(client, rider, offer_id)
    before = await load_state(engine, order_id)

    repeated = [await accept(client, rider, offer_id) for _ in range(3)]

    for response in repeated:
        assert (response.status_code, response.json()) == (200, first.json())
    assert await load_state(engine, order_id) == before
    assert await count_active_orders(engine, rider) == 1


# Checks that rules for new offers do not apply to a repetition.
async def test_repetition_works_when_a_new_acceptance_would_not(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    add: AddRiders,
    unused_tcp_port: int,
) -> None:
    """The rider is full, busy and offline, the deadline is over, Redis is down."""
    [rider] = await add(capacity=1)
    order_id, [offer_id] = await offer_order(engine, [rider])
    await accept(client, rider, offer_id)
    await age_rider(redis, settings, rider, 3600)
    await change(engine, Rider, rider, availability_status=RiderAvailability.BUSY)
    await pass_time(engine, order_id, 3600)
    before = await load_state(engine, order_id)
    without_redis = settings.model_copy(
        update={"redis_url": SecretStr(f"redis://127.0.0.1:{unused_tcp_port}/0")}
    )

    async with open_started_client(create_app(without_redis)) as broken_client:
        answers = [
            await accept(client, rider, offer_id),
            await accept(broken_client, rider, offer_id),
        ]

    assert [answer.status_code for answer in answers] == [200, 200]
    assert await load_state(engine, order_id) == before


# Checks a very late repetition.
@pytest.mark.parametrize("status", [OrderStatus.PICKED_UP, OrderStatus.DELIVERED])
async def test_repetition_after_the_order_moved_on(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders, status: OrderStatus
) -> None:
    """The answer is still true, and the order does not go back."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    await accept(client, rider, offer_id)
    for step in ("PICKED_UP", "DELIVERED")[: 1 + (status is OrderStatus.DELIVERED)]:
        changed = await client.post(
            f"/api/orders/{order_id}/status",
            json={"status": step},
            headers=make_actor(ActorRole.RIDER, str(rider)).headers,
        )
        assert changed.status_code == 200
    before = await load_state(engine, order_id)

    response = await accept(client, rider, offer_id)

    assert (response.status_code, response.json()["status"]) == (200, "ACCEPTED")
    assert await load_state(engine, order_id) == before
    assert before["order"][1] is status


# Checks that a repetition is no way around the permission.
async def test_losers_and_strangers_cannot_use_a_successful_acceptance(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Only the winner gets a positive answer."""
    winner, loser = await add(2)
    order_id, [won, lost] = await offer_order(engine, [winner, loser])
    await accept(client, winner, won)
    before = await load_state(engine, order_id)

    stranger = await accept(client, loser, won)
    too_late = await accept(client, loser, lost)

    assert stranger.status_code == 403
    assert (too_late.status_code, too_late.json()) == (
        409,
        {"detail": "Order was already assigned to a rider"},
    )
    assert await load_state(engine, order_id) == before


# --- Access ---


# Checks everyone who is not the rider in the URL.
async def test_only_the_rider_may_accept(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Missing token, wrong role and wrong rider leave the offer open."""
    rider, other = await add(2)
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)
    path = f"/api/riders/{rider}/offers/{offer_id}/accept"

    unknown = await client.post(path)
    expired = await accept(
        client, rider, offer_id, make_actor(ActorRole.RIDER, str(rider), age=120)
    )
    wrong_role = [
        # Even with the ID of the rider in the token.
        await accept(client, rider, offer_id, make_actor(role, str(rider)))
        for role in (ActorRole.CUSTOMER, ActorRole.RESTAURANT)
    ]
    wrong_rider = await accept(
        client, rider, offer_id, make_actor(ActorRole.RIDER, str(other))
    )

    assert (unknown.status_code, expired.status_code) == (401, 401)
    assert [answer.status_code for answer in wrong_role] == [403, 403]
    assert wrong_rider.status_code == 403
    assert wrong_rider.json() == {"detail": "You can only accept your own offers"}
    assert await load_state(engine, order_id) == before


# Checks a rider who uses their own URL with a foreign offer.
async def test_offer_of_another_rider_is_refused(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """The offer itself says whose it is."""
    rider, thief = await add(2)
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)

    response = await accept(client, thief, offer_id)

    assert response.status_code == 403
    assert response.json() == {"detail": "This offer was made to another rider"}
    assert await load_state(engine, order_id) == before


# Checks IDs that lead nowhere.
async def test_unknown_and_malformed_offers(
    client: AsyncClient, add: AddRiders
) -> None:
    """404 for an unknown ID, 422 for something that is no ID."""
    [rider] = await add()

    missing = await accept(client, rider, uuid.uuid4())
    malformed = await accept(client, rider, "abc")

    assert (missing.status_code, missing.json()) == (
        404,
        {"detail": "Offer not found"},
    )
    assert malformed.status_code == 422


# --- Offers and orders that cannot be accepted ---


# Checks an offer whose time is over, before a worker has noticed.
async def test_overdue_offer_is_refused_although_it_is_pending(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """The time decides, not the stored status."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider], seconds_left=-0.01)
    before = await load_state(engine, order_id)

    response = await accept(client, rider, offer_id)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "Offer has expired"},
    )
    assert await load_state(engine, order_id) == before


# Checks offers that ended before.
@pytest.mark.parametrize(
    ("status", "message"),
    [
        (OfferStatus.EXPIRED, "Offer has expired"),
        (
            OfferStatus.CANCELLED,
            "Offer can no longer be accepted: it is CANCELLED",
        ),
    ],
)
async def test_ended_offer_is_refused(
    client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    status: OfferStatus,
    message: str,
) -> None:
    """An ended offer never comes back to life."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    await change(engine, RiderOffer, offer_id, status=status)
    before = await load_state(engine, order_id)

    response = await accept(client, rider, offer_id)

    assert (response.status_code, response.json()) == (409, {"detail": message})
    assert await load_state(engine, order_id) == before


# Checks orders in every unsuitable state that the database allows.
@pytest.mark.parametrize(
    ("values", "message"),
    [
        pytest.param(
            {
                "current_status": OrderStatus.PLACED,
                "payment_status": PaymentStatus.PENDING,
                "paid_at": None,
                "dispatch_status": DispatchStatus.NOT_STARTED,
            },
            "Order has not been paid",
            id="unpaid",
        ),
        pytest.param(
            {
                "current_status": OrderStatus.ACCEPTED,
                "dispatch_status": DispatchStatus.NOT_STARTED,
            },
            "Order is not waiting for a rider",
            id="not-prepared",
        ),
        pytest.param(
            cancelled_and_refunded(),
            "Order is not waiting for a rider",
            id="cancelled",
        ),
        pytest.param(
            {"dispatch_status": DispatchStatus.NOT_STARTED},
            "Order is not waiting for a rider",
            id="not-dispatched",
        ),
    ],
)
async def test_unsuitable_order_is_refused(
    client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    values: dict[str, Any],
    message: str,
) -> None:
    """A valid offer alone is not enough."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider], **values)
    before = await load_state(engine, order_id)

    response = await accept(client, rider, offer_id)

    assert (response.status_code, response.json()) == (409, {"detail": message})
    assert await load_state(engine, order_id) == before


# Checks a dispatch that is over or never began.
@pytest.mark.parametrize("problem", ["finished", "missing"])
async def test_offer_without_an_open_job_is_refused(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders, problem: str
) -> None:
    """Contradictory data leads to a refusal, not to an assignment."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    async with AsyncSession(engine) as session, session.begin():
        job = DispatchJob.order_id == order_id
        await session.execute(
            update(DispatchJob).where(job).values(finished_at=func.now())
            if problem == "finished"
            else delete(DispatchJob).where(job)
        )
    before = await load_state(engine, order_id)

    response = await accept(client, rider, offer_id)

    assert response.status_code == 409
    assert await load_state(engine, order_id) == before


# --- Is the rider there? ---


# Checks both sides of the limit of 60 seconds.
async def test_silent_rider_is_offline(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    add: AddRiders,
) -> None:
    """59 seconds of silence are fine, 61 are not. A new location helps."""
    [rider] = await add()
    _, [first_offer] = await offer_order(engine, [rider])
    second, [second_offer] = await offer_order(engine, [rider])
    await age_rider(redis, settings, rider, 57)
    assert (await accept(client, rider, first_offer)).status_code == 200
    await age_rider(redis, settings, rider, 4)
    before = await load_state(engine, second)

    response = await accept(client, rider, second_offer)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "You are offline. Send your location, then try again"},
    )
    assert await load_state(engine, second) == before
    await client.post(
        f"/api/riders/{rider}/location",
        json={"lat": 28.61, "lng": 77.03},
        headers=make_actor(ActorRole.RIDER, str(rider)).headers,
    )
    assert (await accept(client, rider, second_offer)).status_code == 200


# Checks a rider who never sent a location.
async def test_rider_without_a_location_is_offline(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    add: AddRiders,
) -> None:
    """Unknown to Redis means offline."""
    [rider] = await add()
    await redis.delete(
        f"{settings.redis_key_prefix}:riders:geo",
        f"{settings.redis_key_prefix}:riders:last_seen",
    )
    _, [offer_id] = await offer_order(engine, [rider])

    assert (await accept(client, rider, offer_id)).status_code == 409


# Checks the deliberate pause.
async def test_busy_rider_is_refused(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """BUSY means no new orders. The other values do not matter."""
    busy, available = await add(2)
    await change(engine, Rider, busy, availability_status=RiderAvailability.BUSY)
    await change(
        engine, Rider, available, availability_status=RiderAvailability.AVAILABLE
    )
    order_id, [busy_offer, other_offer] = await offer_order(engine, [busy, available])
    before = await load_state(engine, order_id)

    response = await accept(client, busy, busy_offer)

    assert (response.status_code, response.json()) == (
        409,
        {"detail": "You are marked as busy"},
    )
    assert await load_state(engine, order_id) == before
    # A refused rider does not keep the others from accepting.
    assert (await accept(client, available, other_offer)).status_code == 200


# Checks that uncertainty never counts as "online".
async def test_stopped_redis_gives_503_and_leaves_the_offer_open(
    settings: Settings,
    client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    unused_tcp_port: int,
) -> None:
    """The rider can accept as soon as Redis is back."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)
    broken = settings.model_copy(
        update={"redis_url": SecretStr(f"redis://127.0.0.1:{unused_tcp_port}/0")}
    )

    async with open_started_client(create_app(broken)) as broken_client:
        response = await accept(broken_client, rider, offer_id)

    assert (response.status_code, response.json()) == (503, TRY_AGAIN)
    assert await load_state(engine, order_id) == before
    assert (await accept(client, rider, offer_id)).status_code == 200


# --- Capacity ---


# Checks each allowed capacity.
@pytest.mark.parametrize("capacity", [1, 2, 3])
async def test_capacity_is_the_limit(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders, capacity: int
) -> None:
    """The last place can be filled, and one more is refused.

    All offers are open from the beginning, so they use no place themselves.
    """
    [rider] = await add(capacity=capacity)
    made = [await offer_order(engine, [rider]) for _ in range(capacity + 1)]
    last_order = made[-1][0]
    before = await load_state(engine, last_order)

    answers = [await accept(client, rider, offer_id) for _, [offer_id] in made]

    assert [answer.status_code for answer in answers] == [200] * capacity + [409]
    assert answers[-1].json() == {
        "detail": "You already have the maximum number of active orders"
    }
    assert await count_active_orders(engine, rider) == capacity
    assert await load_state(engine, last_order) == before


# Checks which orders fill a place.
@pytest.mark.parametrize(
    ("values", "dispatch_status", "expected"),
    [
        ({"current_status": OrderStatus.READY}, DispatchStatus.ASSIGNED, 409),
        ({"current_status": OrderStatus.PICKED_UP}, DispatchStatus.ASSIGNED, 409),
        ({"current_status": OrderStatus.DELIVERED}, DispatchStatus.COMPLETED, 200),
        (cancelled_and_refunded(), DispatchStatus.ASSIGNED, 200),
    ],
)
async def test_only_active_orders_fill_places(
    client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    values: dict[str, Any],
    dispatch_status: DispatchStatus,
    expected: int,
) -> None:
    """Delivered and cancelled orders are no burden any more."""
    [rider] = await add(capacity=1)
    await add_orders(engine, rider, 1, dispatch_status=dispatch_status, **values)
    _, [offer_id] = await offer_order(engine, [rider])

    assert (await accept(client, rider, offer_id)).status_code == expected


# --- Failures ---


# Lets PostgreSQL refuse one step of the assignment.
@asynccontextmanager
async def refused(engine: AsyncEngine, trigger: str) -> AsyncIterator[None]:
    """Raise a database error at a chosen moment while the block runs.

    Args:
        engine: Engine connected to the temporary test database.
        trigger: SQL between the name of the trigger and its function.
    """
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN RAISE EXCEPTION 'simulated failure'; END $$"
            )
        )
        kind = "CONSTRAINT TRIGGER" if "DEFERRED" in trigger else "TRIGGER"
        await connection.execute(
            text(
                f"CREATE {kind} refuse_change {trigger} "
                "EXECUTE FUNCTION refuse_change()"
            )
        )
    try:
        yield
    finally:
        async with engine.begin() as connection:
            # CASCADE also removes the trigger that uses the function.
            await connection.execute(text("DROP FUNCTION refuse_change() CASCADE"))


# Checks that all changes are saved or none.
@pytest.mark.parametrize(
    "trigger",
    [
        pytest.param(
            "AFTER UPDATE ON rider_offers FOR EACH ROW WHEN (NEW.status = 'ACCEPTED')",
            id="after-accepting-the-offer",
        ),
        pytest.param(
            "AFTER UPDATE ON orders FOR EACH ROW", id="after-updating-the-order"
        ),
        pytest.param(
            "BEFORE UPDATE ON rider_offers FOR EACH ROW "
            "WHEN (NEW.status = 'CANCELLED')",
            id="while-cancelling-competitors",
        ),
        pytest.param(
            "BEFORE UPDATE ON dispatch_jobs FOR EACH ROW", id="while-finishing-the-job"
        ),
        pytest.param(
            "AFTER UPDATE ON dispatch_jobs INITIALLY DEFERRED FOR EACH ROW",
            id="during-the-commit",
        ),
    ],
)
async def test_failure_undoes_every_change(
    outside_client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    trigger: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing is saved or reported, no lock stays, and a retry works."""
    winner, loser = await add(2)
    order_id, [offer_id, _] = await offer_order(engine, [winner, loser])
    before = await load_state(engine, order_id)

    with caplog.at_level(logging.INFO):
        async with refused(engine, trigger):
            response = await accept(outside_client, winner, offer_id)

    assert response.status_code >= 500
    assert "simulated" not in response.text
    assert await load_state(engine, order_id) == before
    assert "Rider assigned" not in caplog.messages
    retry = await accept(outside_client, winner, offer_id)
    assert retry.status_code == 200


# Checks the last line of defence.
async def test_unique_index_stops_a_second_winner(
    outside_client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """Contradictory data that our checks do not expect cannot do harm."""
    first, second = await add(2)
    order_id, [first_offer, second_offer] = await offer_order(engine, [first, second])
    # Someone ignored the protocol: an accepted offer, but no assignment.
    await change(
        engine,
        RiderOffer,
        first_offer,
        status=OfferStatus.ACCEPTED,
        responded_at=func.now(),
    )
    before = await load_state(engine, order_id)

    response = await accept(outside_client, second, second_offer)

    assert (response.status_code, response.text) == (500, "Internal Server Error")
    assert await load_state(engine, order_id) == before


# Checks an outage of PostgreSQL.
async def test_stopped_postgres_gives_503(
    settings: Settings, client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """The rider is told to try again, and the same request works later."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)
    url = make_url(settings.database_url.get_secret_value())

    async with open_proxy(url.host or "127.0.0.1", url.port or 5432) as proxy:
        through = settings.model_copy(
            update={"database_url": through_proxy(settings.database_url, proxy.port)}
        )
        async with open_started_client(create_app(through)) as fragile_client:
            await proxy.stop()
            during = await accept(fragile_client, rider, offer_id)
            assert await load_state(engine, order_id) == before
            await proxy.start()
            after = await accept(fragile_client, rider, offer_id)

    assert (during.status_code, during.json()) == (503, TRY_AGAIN)
    assert after.status_code == 200


# --- Logs and documentation ---


# Checks what can be found in the logs later.
async def test_logs_contain_ids_but_no_private_data(
    client: AsyncClient,
    engine: AsyncEngine,
    add: AddRiders,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Assignment, repetition and refusal are reported with their IDs."""
    winner, loser = await add(2)
    order_id, [won, lost] = await offer_order(engine, [winner, loser])
    token = make_actor(ActorRole.RIDER, str(winner))

    with caplog.at_level(logging.INFO):
        await accept(client, winner, won, token)
        await accept(client, winner, won, token)
        await accept(client, loser, lost)

    records = {r.message: r for r in caplog.records if r.name.startswith("app.")}
    job = await load_job(engine, order_id)
    for message in ("Rider assigned", "Dispatch job finished"):
        record = records[message]
        assert (record.order_id, record.rider_id, record.offer_id, record.job_id) == (
            str(order_id),
            str(winner),
            str(won),
            str(job.id),
        )
    assert records["Competing offers closed"].closed_offer_ids == str(lost)
    assert records["Acceptance repeated"].offer_id == str(won)
    assert records["Acceptance rejected"].reason == "OrderAlreadyAssignedError"
    assert records["Acceptance rejected"].order_id == str(order_id)
    assert caplog.messages.count("Rider assigned") == 1
    output = "".join(str(vars(record)) for record in caplog.records)
    assert token.token not in output
    assert (await load_order(engine, order_id)).delivery_address not in output


# Checks the public documentation.
async def test_endpoint_is_documented(client: AsyncClient) -> None:
    """Swagger UI shows every answer, asks for a token and needs no body."""
    schema = (await client.get("/openapi.json")).json()

    path = "/api/riders/{rider_id}/offers/{offer_id}/accept"
    endpoint = schema["paths"][path]["post"]
    assert endpoint["responses"].keys() == {
        "200", "401", "403", "404", "409", "422", "503",
    }  # fmt: skip
    assert endpoint["security"]
    assert "requestBody" not in endpoint


# Checks that a customer still sees the normal order format.
async def test_assigned_order_shows_its_rider(
    client: AsyncClient, engine: AsyncEngine, add: AddRiders
) -> None:
    """The rider may read the order from now on."""
    [rider] = await add()
    order_id, [offer_id] = await offer_order(engine, [rider])
    headers = make_actor(ActorRole.RIDER, str(rider)).headers
    assert (await client.get(f"/api/orders/{order_id}", headers=headers)).is_error

    await accept(client, rider, offer_id)

    order = await client.get(f"/api/orders/{order_id}", headers=headers)
    assert order.status_code == 200
    assert (order.json()["status"], order.json()["dispatch_status"]) == (
        "READY",
        "ASSIGNED",
    )
    assert (await load_order(engine, order_id)).rider_id == rider
    assert await count_active_orders(engine, rider) == 1
    async with AsyncSession(engine) as session:
        assert (await session.get_one(Order, order_id)).rider_id == rider
