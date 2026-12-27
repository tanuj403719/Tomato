"""Tests that demonstrations are separated from each other and from ordinary traffic.

PostgreSQL and Redis are real. Each test uses riders in the same place, so that only the
scope can tell them apart.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.db.postgres import create_session_factory
from app.dependencies.riders import create_rider_location_service
from app.dependencies.tracking import create_tracking_notifier
from app.models import DemoSessionRecord, DispatchJob, Order, OutboxEvent, Rider
from app.models.enums import DispatchStatus, OfferStatus
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.demo_sessions import DemoSession, DemoSessionRepository
from app.services.maintenance import DispatchReconciler
from tests.integration.acceptance import accept, load_state, offer_order
from tests.integration.conftest import DEMO_ACCESS_CODE
from tests.integration.database import wait_until_blocked
from tests.integration.demo import (
    DEMO_HEADER,
    SESSION_PATH,
    open_browser,
    open_demo_app,
    pay,
    request_demo,
)
from tests.integration.dispatch import (
    add_job,
    add_ready_order,
    interrupt_search,
    load_job,
    load_offers,
    load_order,
    make_consumer,
    make_dispatcher,
    pass_time,
    send_message,
)
from tests.integration.factories import make_customer, make_restaurant
from tests.integration.order_api import (
    TestActor,
    create_actors,
    make_actor,
    order_body,
    place_order,
)
from tests.integration.rider_locations import (
    RESTAURANT_LATITUDE,
    RESTAURANT_LONGITUDE,
    add_riders,
    make_repository,
)
from tests.integration.tracking import follow, serve

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_jobs")]


# --- Preparation ---


# Saves the record of a demonstration.
async def add_demo(
    engine: AsyncEngine, seconds_left: float = 3600, *, has_ended: bool = False
) -> uuid.UUID:
    """Create a demo session without the API.

    Args:
        engine: Engine connected to the test database.
        seconds_left: Time until it expires. Negative if it has expired.
        has_ended: Whether the visitor has ended it.

    Returns:
        ID of the session.
    """
    now = datetime.now(UTC)
    record = DemoSessionRecord(
        id=uuid.uuid4(),
        expires_at=now + timedelta(seconds=seconds_left),
        ended_at=now if has_ended else None,
    )
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(record)
        await session.commit()
    return record.id


# Ends a demonstration behind the back of the application.
async def end_demo(engine: AsyncEngine, demo_id: uuid.UUID) -> None:
    """Mark a session as ended.

    Args:
        engine: Engine connected to the test database.
        demo_id: Session to end.
    """
    async with AsyncSession(engine) as session, session.begin():
        assert await DemoScopeRepository(session).end(demo_id)


# Describes an order of a demonstration.
def in_demo(demo_id: uuid.UUID | None) -> dict[str, Any]:
    """Return the order values that place an order in a scope.

    Args:
        demo_id: Demonstration, or None for an ordinary order.
    """
    return {
        "demo_session_id": demo_id,
        "customer": make_customer(demo_session_id=demo_id),
        "restaurant": make_restaurant(
            latitude=RESTAURANT_LATITUDE,
            longitude=RESTAURANT_LONGITUDE,
            demo_session_id=demo_id,
        ),
    }


# Saves riders of a demonstration and brings them online.
async def add_demo_riders(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    demo_id: uuid.UUID | None,
    distances_km: list[float],
) -> list[uuid.UUID]:
    """Create one rider per distance, all in the index of their own scope.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the current test.
        demo_id: Their demonstration, or None for ordinary riders.
        distances_km: Distances from the restaurant.

    Returns:
        The rider IDs in the same sequence.
    """
    riders = [
        Rider(id=uuid.uuid4(), name="Rider", demo_session_id=demo_id)
        for _ in distances_km
    ]
    ids = [rider.id for rider in riders]
    async with AsyncSession(engine) as session, session.begin():
        session.add_all(riders)
    locations = make_repository(redis, settings).for_scope(demo_id)
    for rider_id, distance in zip(ids, distances_km, strict=True):
        await locations.save(
            rider_id,
            RESTAURANT_LATITUDE + distance / 111.226,
            RESTAURANT_LONGITUDE,
            add_unknown=True,
        )
    return ids


# Lists who was asked.
async def asked_riders(engine: AsyncEngine, order_id: uuid.UUID) -> list[uuid.UUID]:
    """Return the riders of all offers of an order.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to look at.
    """
    return [offer.rider_id for offer in await load_offers(engine, order_id)]


# --- Dispatch ---


# Checks the main promise of the isolation.
async def test_each_order_is_offered_only_within_its_scope(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Three scopes share the same streets. The strangers are always nearer."""
    batch = settings.model_copy(update={"dispatch_offer_batch_size": 3})
    first, second = await add_demo(engine), await add_demo(engine)
    riders = {
        first: await add_demo_riders(engine, redis, settings, first, [1.0, 1.1]),
        second: await add_demo_riders(engine, redis, settings, second, [0.5, 0.6]),
        None: await add_demo_riders(engine, redis, settings, None, [0.1, 0.2]),
    }
    orders = {scope: await add_job(engine, **in_demo(scope)) for scope in riders}

    await make_dispatcher(engine, redis, batch).process_due_jobs(stop)

    for scope, order_id in orders.items():
        assert sorted(await asked_riders(engine, order_id)) == sorted(riders[scope])


# Checks that a crowd of strangers cannot hide the right rider.
async def test_strangers_do_not_use_up_the_candidate_limit(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Only four riders are examined, and twelve strangers are nearer."""
    small = settings.model_copy(update={"rider_search_max_candidates": 4})
    demo, other = await add_demo(engine), await add_demo(engine)
    await add_demo_riders(engine, redis, settings, None, [0.1] * 6)
    await add_demo_riders(engine, redis, settings, other, [0.1] * 6)
    [mine] = await add_demo_riders(engine, redis, settings, demo, [2.5])
    order_id = await add_job(engine, **in_demo(demo))

    await make_dispatcher(engine, redis, small).process_due_jobs(stop)

    assert await asked_riders(engine, order_id) == [mine]


# Checks that PostgreSQL has the last word, not Redis.
@pytest.mark.parametrize("is_demo_order", [True, False])
async def test_wrong_entry_in_redis_leads_to_no_offer(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    is_demo_order: bool,
) -> None:
    """A rider of another scope was written into the index by mistake."""
    demo = await add_demo(engine)
    [stranger] = await add_demo_riders(
        engine, redis, settings, None if is_demo_order else demo, [0.5]
    )
    scope = demo if is_demo_order else None
    await (
        make_repository(redis, settings)
        .for_scope(scope)
        .save(stranger, RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE, add_unknown=True)
    )
    order_id = await add_job(engine, **in_demo(scope))

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert await asked_riders(engine, order_id) == []


# Checks the transaction that saves offers by itself.
async def test_search_result_is_checked_again_before_offers_are_saved(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even if the search itself returned a stranger, no offer is created."""
    demo = await add_demo(engine)
    [rider] = await add_demo_riders(engine, redis, settings, demo, [0.5])
    order_id = await add_job(engine, **in_demo(demo))

    # Moves the rider to another demonstration at the worst moment.
    async def move_rider() -> None:
        """Change the scope, which the application itself never does."""
        other = await add_demo(engine)
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(
                update(Rider).where(Rider.id == rider).values(demo_session_id=other)
            )

    interrupt_search(monkeypatch, move_rider)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert await asked_riders(engine, order_id) == []
    assert (await load_job(engine, order_id)).finished_at is None


# Checks that the scope does not live in the memory of a worker.
async def test_scope_survives_restarts_and_repeated_messages(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Three workers in turn handle one order: receive, repeat, and dispatch."""
    demo = await add_demo(engine)
    await add_demo_riders(engine, redis, settings, None, [0.1])
    [mine] = await add_demo_riders(engine, redis, settings, demo, [1])
    message = await add_ready_order(engine, **in_demo(demo))
    await send_message(redis, settings, message)
    await make_consumer(engine, redis, settings, "first").consume(stop)
    # The same event arrives again, much later and at another worker.
    await send_message(redis, settings, message)
    await make_consumer(engine, redis, settings, "second").consume(stop)

    await make_dispatcher(engine, redis, settings, "third").process_due_jobs(stop)

    assert await asked_riders(engine, message.order_id) == [mine]
    async with AsyncSession(engine) as session:
        jobs = select(func.count()).where(DispatchJob.order_id == message.order_id)
        assert await session.scalar(jobs) == 1


# Checks that a loss of Redis mixes nothing up.
async def test_lost_index_is_rebuilt_in_the_right_scope(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """After Redis has forgotten a rider, their next location puts them back."""
    demo = (await request_demo(client)).json()
    scope = uuid.UUID(demo["id"])
    rider = TestActor(demo["riders"][0]["id"], demo["riders"][0]["token"])
    everyone = make_repository(redis, settings)
    await send_location(client, rider)
    await everyone.for_scope(scope).remove_all()

    assert (await send_location(client, rider)).status_code == 200

    rider_id = uuid.UUID(rider.id)
    assert await everyone.for_scope(scope).find(rider_id) is not None
    assert await everyone.find(rider_id) is None


# --- The end of a demonstration ---


# Checks every place where the search can notice the end.
@pytest.mark.parametrize("moment", ["before the search", "during the search"])
@pytest.mark.parametrize("how", ["ended", "expired"])
async def test_search_stops_with_the_demonstration(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
    how: str,
) -> None:
    """The job ends for good. The order itself stays READY: nothing is invented."""
    demo = await add_demo(engine)
    await add_demo_riders(engine, redis, settings, demo, [0.5])
    order_id = await add_job(engine, **in_demo(demo))

    # Ends the demonstration in one of the two possible ways.
    async def finish_demo() -> None:
        """End the session, or let its time run out."""
        if how == "ended":
            await end_demo(engine, demo)
            return
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(
                update(DemoSessionRecord)
                .where(DemoSessionRecord.id == demo)
                .values(expires_at=func.now() - timedelta(seconds=1))
            )

    if moment == "before the search":
        await finish_demo()
    else:
        interrupt_search(monkeypatch, finish_demo)
    dispatcher = make_dispatcher(engine, redis, settings)
    assert await dispatcher.process_due_jobs(stop)

    assert await asked_riders(engine, order_id) == []
    order, job = await load_order(engine, order_id), await load_job(engine, order_id)
    assert (order.current_status, order.dispatch_status) == ("READY", "FAILED")
    assert job.finished_at is not None
    assert job.last_error == "Demo session ended"
    # Nobody tries again.
    assert not await dispatcher.process_due_jobs(stop)


# Checks what happens to open offers.
async def test_open_offers_run_out_after_the_end(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """Nobody can accept them any more, and after their deadline the job ends."""
    demo = await add_demo(engine)
    [rider] = await add_demo_riders(engine, redis, settings, demo, [0.5])
    order_id, [offer_id] = await offer_order(engine, [rider], **in_demo(demo))
    actor = make_actor(ActorRole.RIDER, str(rider), demo_session_id=demo)
    await end_demo(engine, demo)

    answer = await accept(client, rider, offer_id, actor)
    await pass_time(engine, order_id, 31)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert answer.status_code == 401
    [offer] = await load_offers(engine, order_id)
    order = await load_order(engine, order_id)
    assert offer.status is OfferStatus.EXPIRED
    assert (order.rider_id, order.dispatch_status) == (None, "FAILED")
    assert (await load_job(engine, order_id)).finished_at is not None


# Checks a message that arrives too late.
@pytest.mark.parametrize("path", ["message", "reconciler"])
async def test_no_job_is_created_after_the_end(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    path: str,
) -> None:
    """Neither a delayed message nor the repair of a lost one starts a search."""
    demo = await add_demo(engine, has_ended=True)
    message = await add_ready_order(engine, **in_demo(demo))
    if path == "message":
        await send_message(redis, settings, message)
        await make_consumer(engine, redis, settings).consume(stop)
    else:
        reconciler = DispatchReconciler(
            create_session_factory(engine),
            create_tracking_notifier(settings, redis),
            lambda: None,
            settings.model_copy(update={"dispatch_reconcile_grace_seconds": 0}),
            "test",
        )
        await reconciler.reconcile(stop)

    order = await load_order(engine, message.order_id)
    assert (order.current_status, order.dispatch_status) == ("READY", "FAILED")
    assert await load_job(engine, message.order_id) is None


# Checks the moment at which both happen at once.
async def test_end_waits_for_a_running_decision(engine: AsyncEngine) -> None:
    """After ``end`` has returned, no transaction can still be assigning a rider."""
    demo = await add_demo(engine)
    async with AsyncSession(engine) as deciding, deciding.begin():
        assert await DemoScopeRepository(deciding).lock_if_active(demo)
        # A second decision does not have to wait for the first one.
        async with AsyncSession(engine) as other, other.begin():
            assert await DemoScopeRepository(other).lock_if_active(demo)
        ending = asyncio.create_task(end_demo(engine, demo))
        await wait_until_blocked(engine)
        assert not ending.done()
    await ending

    async with AsyncSession(engine) as late, late.begin():
        assert not await DemoScopeRepository(late).lock_if_active(demo)


# --- Orders ---


# Checks that customers stay within their scope.
async def test_nobody_orders_at_a_restaurant_of_another_scope(
    settings: Settings, engine: AsyncEngine
) -> None:
    """All six ways across a border are refused as if there were no restaurant."""
    async with (
        open_demo_app(settings) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        demos = [(await request_demo(who)).json() for who in (browser, other)]
        [customer] = await create_actors(browser, "customers")
        [restaurant] = await create_actors(browser, "restaurants")
        scopes = [
            (actor_of(demo, "customers"), actor_of(demo, "restaurants"))
            for demo in demos
        ] + [(customer, restaurant)]
        answers = {}
        for number, (buyer, _) in enumerate(scopes):
            for target, (_, kitchen) in enumerate(scopes):
                # A forged field in the body must change nothing.
                body = order_body(kitchen, demo_session_id=demos[1]["id"])
                answer = await place_order(browser, buyer, body)
                answers[number, target] = answer

    for (number, target), answer in answers.items():
        assert answer.status_code == (201 if number == target else 404)
        if number != target:
            assert answer.json() == {"detail": "Restaurant not found"}
    async with AsyncSession(engine) as session:
        stored = [
            (await session.get_one(Order, uuid.UUID(answers[n, n].json()["id"])))
            for n in range(3)
        ]
    assert [
        order.demo_session_id and str(order.demo_session_id) for order in stored
    ] == [
        demos[0]["id"],
        demos[1]["id"],
        None,
    ]


# --- Acceptance ---


# Checks every way in which a stranger can try to get an order.
async def test_rider_of_another_demo_cannot_accept(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The offer of somebody else is refused, and the order stays as it is."""
    first, second = await add_demo(engine), await add_demo(engine)
    [mine] = await add_demo_riders(engine, redis, settings, first, [0.5])
    [stranger] = await add_demo_riders(engine, redis, settings, second, [0.5])
    order_id, [offer_id] = await offer_order(engine, [mine], **in_demo(first))
    before = await load_state(engine, order_id)
    foreign = make_actor(ActorRole.RIDER, str(stranger), demo_session_id=second)

    own_path = await accept(client, stranger, offer_id, foreign)
    foreign_path = await accept(client, mine, offer_id, foreign)

    assert (own_path.status_code, foreign_path.status_code) == (403, 403)
    assert await load_state(engine, order_id) == before


# Checks the last line of defence.
async def test_acceptance_checks_the_scope_itself(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """An offer across the border exists, although it should not. It is worthless.

    The rider was even written into the wrong index, so only PostgreSQL can tell.
    """
    first, second = await add_demo(engine), await add_demo(engine)
    [stranger] = await add_demo_riders(engine, redis, settings, second, [0.5])
    await (
        make_repository(redis, settings)
        .for_scope(first)
        .save(stranger, RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE, add_unknown=True)
    )
    order_id, [offer_id] = await offer_order(engine, [stranger], **in_demo(first))
    before = await load_state(engine, order_id)
    actor = make_actor(ActorRole.RIDER, str(stranger), demo_session_id=second)

    answer = await accept(client, stranger, offer_id, actor)

    assert answer.status_code == 403
    assert await load_state(engine, order_id) == before


# Checks the race within one demonstration.
async def test_exactly_one_rider_of_a_demo_wins(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Three riders accept at the same moment."""
    demo = await add_demo(engine)
    riders = await add_demo_riders(engine, redis, settings, demo, [0.5, 0.6, 0.7])
    order_id, offers = await offer_order(engine, riders, **in_demo(demo))

    answers = await asyncio.gather(
        *(
            accept(
                client,
                rider,
                offer,
                make_actor(ActorRole.RIDER, str(rider), demo_session_id=demo),
            )
            for rider, offer in zip(riders, offers, strict=True)
        )
    )

    assert sorted(answer.status_code for answer in answers) == [200, 409, 409]
    order = await load_order(engine, order_id)
    assert order.dispatch_status is DispatchStatus.ASSIGNED


# --- Locations ---


# Sends where a rider is.
async def send_location(client: AsyncClient, rider: TestActor) -> Any:
    """Report a position at the restaurant.

    Args:
        client: Client for the application.
        rider: The rider.
    """
    return await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": RESTAURANT_LATITUDE, "lng": RESTAURANT_LONGITUDE},
        headers=rider.headers,
    )


# Reads an actor from the description of a session.
def actor_of(demo: dict[str, Any], kind: str, number: int = 0) -> TestActor:
    """Return a customer or restaurant of a session.

    Args:
        demo: Body of the response.
        kind: ``customers`` or ``restaurants``.
        number: Place in the list.
    """
    return TestActor(demo[kind][number]["id"], demo[kind][number]["token"])


# Checks that an index can only contain the riders of its scope.
async def test_location_cannot_enter_another_index(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Even a correctly signed token with the wrong scope puts nobody there."""
    first, second = await add_demo(engine), await add_demo(engine)
    everyone = make_repository(redis, settings)
    [rider] = await add_demo_riders(engine, redis, settings, first, [0.5])
    await everyone.for_scope(first).remove_all()

    for scope in (second, None):
        wrong = make_actor(ActorRole.RIDER, str(rider), demo_session_id=scope)
        assert (await send_location(client, wrong)).status_code == 404

    for scope in (first, second, None):
        assert await everyone.for_scope(scope).find(rider) is None


# Checks how old positions disappear.
async def test_cleanup_and_expiry_stay_within_their_scope(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The regular cleanup is for ordinary riders. Those of a demo expire in Redis."""
    demo, other = await add_demo(engine), await add_demo(engine)
    everyone = make_repository(redis, settings)
    [ordinary] = await add_riders(engine, redis, settings, [0.5])
    await add_demo_riders(engine, redis, settings, demo, [0.5])
    [neighbour] = await add_demo_riders(engine, redis, settings, other, [0.5])
    prefix = settings.redis_key_prefix
    demo_keys = [f"{prefix}:demo-riders:{demo}:{name}" for name in ("geo", "last_seen")]
    for key in (demo_keys[1], f"{prefix}:riders:last_seen"):
        for member in await redis.zrange(key, 0, -1):
            await redis.zincrby(key, -3_600_000, member)

    async with AsyncSession(engine) as session:
        service = create_rider_location_service(settings, session, redis)
        assert await service.remove_stale_riders() == 1

    assert await everyone.find(ordinary) is None
    for key in demo_keys:
        assert 3500 < await redis.ttl(key) <= 3600
    assert await redis.ttl(f"{prefix}:riders:geo") in (-1, -2)
    # A demonstration can be cleaned without touching its neighbours.
    assert await everyone.for_scope(demo).remove_stale(10) == 1
    await everyone.for_scope(demo).remove_all()
    assert (await everyone.for_scope(other).find(neighbour)).is_online
    with pytest.raises(ValueError, match="Only the riders of a demonstration"):
        await everyone.remove_all()


# Checks that a rider is not found because their session is unknown there.
async def test_ordinary_search_never_sees_demo_riders(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The default of the search is the ordinary scope, as it always was."""
    demo = await add_demo(engine)
    [ordinary] = await add_riders(engine, redis, settings, [1])
    [mine] = await add_demo_riders(engine, redis, settings, demo, [0.5])
    place = (RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE)

    async with AsyncSession(engine) as session:
        service = create_rider_location_service(settings, session, redis)
        usual = await service.find_nearby_riders(*place)
        within = await service.find_nearby_riders(*place, demo_session_id=demo)

    assert [rider.rider_id for rider in usual] == [ordinary]
    assert [rider.rider_id for rider in within] == [mine]


# --- Tokens and sessions ---


# Checks that ending a session takes effect at once.
async def test_tokens_stop_working_when_the_session_ends(client: AsyncClient) -> None:
    """All nine tokens are refused everywhere, although their time is not over."""
    demo = (await request_demo(client)).json()
    actors = [
        actor_of(demo, kind, number)
        for kind in ("customers", "restaurants", "riders")
        for number in range(3)
    ]
    [ordinary] = await create_actors(client, "customers")
    for actor in actors:
        answer = await client.get("/api/orders", headers=actor.headers)
        assert answer.status_code == 200

    await client.delete(SESSION_PATH, headers=DEMO_HEADER)

    for actor in actors:
        answer = await client.get("/api/orders", headers=actor.headers)
        assert answer.status_code == 401
        assert answer.json() == {"detail": "The demo session has ended"}
    assert (await send_location(client, actors[-1])).status_code == 401
    # Everybody else is not affected.
    answer = await client.get("/api/orders", headers=ordinary.headers)
    assert answer.status_code == 200


# Checks a session whose end was reached.
async def test_expired_session_refuses_its_tokens(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """The record in PostgreSQL decides, even if the token is still valid."""
    demo = await add_demo(engine, seconds_left=-1)
    unknown = uuid.uuid4()

    for scope in (demo, unknown):
        actor = make_actor(ActorRole.RIDER, demo_session_id=scope)
        assert (await send_location(client, actor)).status_code == 401


# Checks that an open stream ends as well.
async def test_stream_closes_when_the_session_ends(
    settings: Settings, engine: AsyncEngine
) -> None:
    """A customer who watches an order is not served beyond the demonstration."""
    quick = settings.model_copy(update={"tracking_refresh_interval_seconds": 0.2})
    async with serve(quick) as server:
        demo = (await request_demo(server.client)).json()
        customer = actor_of(demo, "customers")
        placed = await place_order(
            server.client, customer, order_body(actor_of(demo, "restaurants"))
        )
        async with follow(server, customer, uuid.UUID(placed.json()["id"])) as stream:
            await stream.next("snapshot")
            await server.client.delete(SESSION_PATH, headers=DEMO_HEADER)
            assert await stream.next("closed") == {"reason": "token_expired"}
            await stream.expect_end()


# Checks what remains from the time before the isolation.
async def test_old_session_without_record_must_start_again(
    client: AsyncClient, redis: Redis, settings: Settings, engine: AsyncEngine
) -> None:
    """Its cookie is worthless, and its riders never reach a new demonstration."""
    # What the application stored before: actors without scope, and only Redis knows
    # that they belong together.
    old_riders = await add_demo_riders(engine, redis, settings, None, [0.1, 0.2, 0.3])
    secret = "secret-from-before"
    old = DemoSession(
        id=uuid.uuid4(),
        customer_ids=[uuid.uuid4()],
        restaurant_ids=[uuid.uuid4()],
        rider_ids=old_riders,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    repository = DemoSessionRepository(redis, settings.redis_key_prefix)
    await repository.save(secret, old)
    old_cookie = {"Cookie": f"tomato_demo_session={secret}"}
    assert await repository.find(secret) is not None

    found = await client.get(SESSION_PATH, headers=old_cookie)
    remains = await repository.find(secret)
    await repository.save(secret, old)
    started = await client.post(
        SESSION_PATH,
        json={"access_code": DEMO_ACCESS_CODE},
        headers=DEMO_HEADER | old_cookie,
    )

    assert found.json() == {"session": None}
    assert remains is None
    assert started.status_code == 201
    new = started.json()
    assert not {rider["id"] for rider in new["riders"]} & {str(r) for r in old_riders}
    async with AsyncSession(engine) as session:
        service = create_rider_location_service(settings, session, redis)
        nearby = await service.find_nearby_riders(
            RESTAURANT_LATITUDE,
            RESTAURANT_LONGITUDE,
            demo_session_id=uuid.UUID(new["id"]),
        )
    assert nearby == []


# Checks that a rider's token opens only their own doors.
async def test_rider_token_works_only_for_its_rider(client: AsyncClient) -> None:
    """Riders of the same demonstration cannot act for each other either."""
    demo = (await request_demo(client)).json()
    first, second = (
        TestActor(rider["id"], rider["token"]) for rider in demo["riders"][:2]
    )
    path = f"/api/riders/{first.id}"

    answers = [
        await client.get(path, headers=second.headers),
        await client.get(f"{path}/offers", headers=second.headers),
        await client.post(
            f"{path}/location", json={"lat": 28.6, "lng": 77}, headers=second.headers
        ),
        await client.post(
            f"{path}/offers/{uuid.uuid4()}/accept", headers=second.headers
        ),
    ]

    assert [answer.status_code for answer in answers] == [403] * 4


# --- Status of a rider ---


# Checks what a rider learns about themselves.
async def test_rider_status_counts_active_orders(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The count and the presence come from the server."""
    demo = (await request_demo(client)).json()
    rider = TestActor(demo["riders"][0]["id"], demo["riders"][0]["token"])
    path = f"/api/riders/{rider.id}"

    before = (await client.get(path, headers=rider.headers)).json()
    sent = (await send_location(client, rider)).json()
    scope = uuid.UUID(demo["id"])
    order_id, [offer_id] = await offer_order(
        engine, [uuid.UUID(rider.id)], **in_demo(scope)
    )
    assert (await accept(client, rider.id, offer_id, rider)).status_code == 200
    after = (await client.get(path, headers=rider.headers)).json()

    assert before == {
        "id": rider.id,
        "name": "Demo Rider 1",
        "capacity": 3,
        "active_orders": 0,
        "is_online": False,
        "location": None,
        "last_seen_at": None,
    }
    assert (after["active_orders"], after["is_online"]) == (1, True)
    assert after["last_seen_at"] == sent["recorded_at"]
    assert after["location"]["lat"] == pytest.approx(RESTAURANT_LATITUDE, abs=1e-5)
    # The rider finds the same order in their list.
    listed = (await client.get("/api/orders", headers=rider.headers)).json()["orders"]
    assert [item["id"] for item in listed] == [str(order_id)]


# Checks the answers to others.
async def test_rider_status_is_private(client: AsyncClient) -> None:
    """Unknown riders get 404, other roles 403, and visitors without token 401."""
    unknown = make_actor(ActorRole.RIDER)
    customer = make_actor(ActorRole.CUSTOMER)
    path = f"/api/riders/{unknown.id}"

    assert (await client.get(path)).status_code == 401
    assert (await client.get(path, headers=customer.headers)).status_code == 403
    assert (await client.get(path, headers=unknown.headers)).status_code == 404


# Checks a complete way through one demonstration, while another one is running.
async def test_complete_delivery_beside_another_demo(
    settings: Settings,
    engine: AsyncEngine,
    redis: Redis,
    stop: asyncio.Event,
) -> None:
    """Order, payment, dispatch, acceptance and delivery stay within the first demo."""
    batch = settings.model_copy(update={"dispatch_offer_batch_size": 3})
    async with (
        open_demo_app(batch) as app,
        open_browser(app) as browser,
        open_browser(app) as neighbour,
    ):
        demo = (await request_demo(browser)).json()
        other = (await request_demo(neighbour)).json()
        places = (await browser.get("/api/demo/restaurants")).json()["restaurants"]
        [place] = [
            item for item in places if item["id"] == demo["restaurants"][0]["id"]
        ]
        for rider in demo["riders"] + other["riders"]:
            answer = await browser.post(
                f"/api/riders/{rider['id']}/location",
                json={"lat": place["latitude"], "lng": place["longitude"]},
                headers=TestActor(rider["id"], rider["token"]).headers,
            )
            assert answer.status_code == 200
        customer, kitchen = actor_of(demo, "customers"), actor_of(demo, "restaurants")
        order_id = (await place_order(browser, customer, order_body(kitchen))).json()[
            "id"
        ]
        assert (await pay(browser, customer, order_id)).status_code == 200
        for status in ("ACCEPTED", "READY"):
            answer = await browser.post(
                f"/api/orders/{order_id}/status",
                json={"status": status},
                headers=kitchen.headers,
            )
            assert answer.status_code == 200
        reconciler = DispatchReconciler(
            create_session_factory(engine),
            create_tracking_notifier(batch, redis),
            lambda: None,
            batch.model_copy(update={"dispatch_reconcile_grace_seconds": 0}),
            "test",
        )
        # Plays the publisher. The reconciler then plays the consumer.
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.order_id == uuid.UUID(order_id))
                .values(published_at=func.now() - timedelta(seconds=1))
            )
        await reconciler.reconcile(stop)
        await make_dispatcher(engine, redis, batch).process_due_jobs(stop)

        for rider in other["riders"]:
            offers = await neighbour.get(
                f"/api/riders/{rider['id']}/offers",
                headers=TestActor(rider["id"], rider["token"]).headers,
            )
            assert offers.json() == []
        winner = TestActor(demo["riders"][1]["id"], demo["riders"][1]["token"])
        [offer] = (
            await browser.get(f"/api/riders/{winner.id}/offers", headers=winner.headers)
        ).json()
        answer = await accept(browser, winner.id, offer["offer_id"], winner)
        assert answer.status_code == 200
        for status in ("PICKED_UP", "DELIVERED"):
            answer = await browser.post(
                f"/api/orders/{order_id}/status",
                json={"status": status},
                headers=winner.headers,
            )
            assert answer.status_code == 200
        state = await browser.get(f"/api/riders/{winner.id}", headers=winner.headers)
        assert state.json()["active_orders"] == 0
