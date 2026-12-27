"""Tests of acceptances that really happen at the same time.

Sending requests together is not enough: they could still run one after another.
Here a separate transaction holds a row that all of them need. Only when PostgreSQL
reports that everyone is waiting, the row is released.
"""

import asyncio
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Sequence
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from redis.asyncio import Redis
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import Actor, ActorRole
from app.db.base import Base
from app.db.postgres import create_session_factory
from app.dependencies.tracking import create_tracking_notifier
from app.main import create_app
from app.models import DispatchJob, Order, Rider, RiderOffer
from app.models.enums import (
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    RiderAvailability,
)
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.schemas.dispatch import DispatchMessage
from app.services.offer_acceptance import MAX_ATTEMPTS, OfferAcceptanceService
from tests.helpers import open_started_client
from tests.integration.acceptance import (
    accept,
    count_active_orders,
    load_state,
    locked,
    offer_order,
)
from tests.integration.database import wait_until_blocked
from tests.integration.dispatch import (
    add_job,
    interrupt_search,
    load_job,
    load_offers,
    load_order,
    load_pending,
    make_consumer,
    make_dispatcher,
    make_due,
    send_message,
)
from tests.integration.factories import cancelled_and_refunded
from tests.integration.rider_locations import (
    add_riders,
    age_rider,
    make_repository,
    place_rider,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_jobs")]


# Lets several requests wait for one row and then run.
async def release_together(
    engine: AsyncEngine,
    model: type[Base],
    row_id: uuid.UUID,
    actions: Sequence[Awaitable[Any]],
) -> list[Any]:
    """Start actions while a row is locked, and unlock it once all are waiting.

    Args:
        engine: Engine connected to the test database.
        model: Model of the row.
        row_id: Row that every action has to lock.
        actions: What should compete.

    Returns:
        The results in the same sequence.
    """
    async with locked(engine, model, row_id):
        tasks = [asyncio.ensure_future(action) for action in actions]
        await wait_until_blocked(engine, len(tasks))
        assert not any(task.done() for task in tasks)
    return await asyncio.gather(*tasks)


# Shortens the comparison of answers.
def codes(responses: Sequence[Response]) -> list[int]:
    """Return the status codes in ascending order.

    Args:
        responses: Answers of the API.
    """
    return sorted(response.status_code for response in responses)


# --- Several riders, one order ---


# Checks that exactly one rider wins.
@pytest.mark.parametrize("count", [2, 3, 8])
async def test_one_of_several_riders_wins(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    count: int,
) -> None:
    """The others are told that the order is taken, and carry nothing."""
    riders = await add_riders(engine, redis, settings, [1] * count)
    order_id, offers = await offer_order(engine, riders)

    responses = await release_together(
        engine,
        Order,
        order_id,
        [accept(client, *pair) for pair in zip(riders, offers, strict=True)],
    )

    assert codes(responses) == [200] + [409] * (count - 1)
    results = zip(riders, responses, strict=True)
    [winner] = [rider for rider, answer in results if answer.is_success]
    for response in responses:
        if response.is_error:
            assert response.json()["detail"] == "Order was already assigned to a rider"
    state = await load_state(engine, order_id)
    assert state["order"][0] == winner
    assert Counter(status for _, status, _ in state["offers"].values()) == {
        OfferStatus.ACCEPTED: 1,
        OfferStatus.CANCELLED: count - 1,
    }
    assert [await count_active_orders(engine, rider) for rider in riders] == [
        int(rider == winner) for rider in riders
    ]


# Checks the waiting rider if the first one fails.
async def test_second_rider_wins_if_the_first_transaction_fails(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """An assignment that is undone does not count."""
    first, second = await add_riders(engine, redis, settings, [1, 1])
    order_id, [_, offer_id] = await offer_order(engine, [first, second])

    async with AsyncSession(engine) as session:
        order = await session.get_one(Order, order_id, with_for_update=True)
        order.rider_id, order.dispatch_status = first, DispatchStatus.ASSIGNED
        await session.flush()
        waiting = asyncio.create_task(accept(client, second, offer_id))
        await wait_until_blocked(engine)
        await session.rollback()

    assert (await waiting).status_code == 200
    assert (await load_order(engine, order_id)).rider_id == second


# --- One rider, several orders ---


# Checks the example of the assignment: capacity 3, two orders carried.
@pytest.mark.parametrize(("capacity", "wins"), [(1, 1), (2, 2), (3, 3)])
async def test_one_rider_never_gets_too_many_orders(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    capacity: int,
    wins: int,
) -> None:
    """Four different orders are locked by four requests. The rider row decides."""
    [rider] = await add_riders(engine, redis, settings, [1], capacity=capacity)
    made = [await offer_order(engine, [rider]) for _ in range(4)]

    responses = await release_together(
        engine, Rider, rider, [accept(client, rider, offer) for _, [offer] in made]
    )

    assert codes(responses) == [200] * wins + [409] * (4 - wins)
    assert await count_active_orders(engine, rider) == capacity
    for (order_id, _), response in zip(made, responses, strict=True):
        state = await load_state(engine, order_id)
        [(_, status, _)] = state["offers"].values()
        if response.is_success:
            assert (state["order"][0], status) == (rider, OfferStatus.ACCEPTED)
        else:
            # The refused order can still be accepted, for example after a delivery.
            assert (state["order"][0], status) == (None, OfferStatus.PENDING)
            assert state["job"][2] is None


# Checks the last free place.
async def test_last_free_place_is_given_once(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """A rider with two of three orders accepts two more at once: one succeeds."""
    [rider] = await add_riders(engine, redis, settings, [1], capacity=3)
    made = [await offer_order(engine, [rider]) for _ in range(4)]
    for _, [offer_id] in made[:2]:
        assert (await accept(client, rider, offer_id)).status_code == 200

    responses = await release_together(
        engine, Rider, rider, [accept(client, rider, offer) for _, [offer] in made[2:]]
    )

    assert codes(responses) == [200, 409]
    assert await count_active_orders(engine, rider) == 3


# Checks many riders and many orders without any help in timing.
async def test_many_riders_and_orders_keep_every_rule(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Four riders with two places each want all six orders at the same moment."""
    riders = await add_riders(engine, redis, settings, [1] * 4, capacity=2)
    made = [await offer_order(engine, riders) for _ in range(6)]
    requests = [
        (rider, offer)
        for _, offers in made
        for rider, offer in zip(riders, offers, strict=True)
    ]

    responses = await asyncio.gather(*(accept(client, *pair) for pair in requests))

    assert codes(responses) == [200] * 6 + [409] * 18
    orders = [await load_order(engine, order_id) for order_id, _ in made]
    assert all(order.dispatch_status is DispatchStatus.ASSIGNED for order in orders)
    assert max(Counter(order.rider_id for order in orders).values()) <= 2


# --- The same request twice ---


# Checks an impatient rider.
async def test_simultaneous_copies_of_a_request_all_succeed(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One copy assigns the order. The others wait and recognise it.

    The rider has a single place, so a copy that was counted twice would fail.
    """
    [rider] = await add_riders(engine, redis, settings, [1], capacity=1)
    order_id, [offer_id] = await offer_order(engine, [rider])

    with caplog.at_level(logging.INFO):
        responses = await release_together(
            engine, Order, order_id, [accept(client, rider, offer_id) for _ in range(4)]
        )

    assert codes(responses) == [200] * 4
    assert len({response.text for response in responses}) == 1
    assert await count_active_orders(engine, rider) == 1
    assert caplog.messages.count("Rider assigned") == 1
    assert caplog.messages.count("Acceptance repeated") == 3


# --- Changes while a request is waiting ---


# Checks that the first look is not trusted.
@pytest.mark.parametrize(
    ("model", "values"),
    [
        pytest.param(Order, cancelled_and_refunded(), id="order"),
        pytest.param(RiderOffer, {"status": OfferStatus.CANCELLED}, id="offer"),
        pytest.param(DispatchJob, {"finished_at": func.now()}, id="job"),
        pytest.param(
            Rider, {"availability_status": RiderAvailability.BUSY}, id="rider"
        ),
    ],
)
async def test_everything_is_checked_again_after_waiting(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    model: type[Base],
    values: dict[str, Any],
) -> None:
    """All was well at the first look, but not when the locks were obtained."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    job = await load_job(engine, order_id)
    row_id = {Order: order_id, RiderOffer: offer_id, DispatchJob: job.id, Rider: rider}[
        model
    ]

    async with locked(engine, model, row_id) as session:
        waiting = asyncio.create_task(accept(client, rider, offer_id))
        await wait_until_blocked(engine)
        await session.execute(update(model).where(model.id == row_id).values(values))

    assert (await waiting).status_code == 409
    assert (await load_order(engine, order_id)).rider_id is None


# Checks an offer that ends while its rider waits.
async def test_waiting_does_not_extend_an_offer(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The request came in time, but the deadline counts when we decide.

    This is a real second. The start of the transaction would still be in time.
    """
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider], seconds_left=1)

    # The rider is the last lock, so the clock must be read after it.
    async with locked(engine, Rider, rider):
        waiting = asyncio.create_task(accept(client, rider, offer_id))
        await wait_until_blocked(engine)
        await asyncio.sleep(1.1)

    response = await waiting
    assert (response.status_code, response.json()) == (
        409,
        {"detail": "Offer has expired"},
    )
    state = await load_state(engine, order_id)
    assert state["order"][0] is None
    assert state["offers"][offer_id][1] is OfferStatus.PENDING


# Checks a rider who goes offline while waiting.
@pytest.mark.parametrize(("sends_location", "expected"), [(True, 200), (False, 409)])
async def test_old_presence_is_checked_again(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    sends_location: bool,
    expected: int,
) -> None:
    """The rider has one second left, and the lock takes longer."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    await age_rider(redis, settings, rider, 59)

    async with locked(engine, Order, order_id):
        waiting = asyncio.create_task(accept(client, rider, offer_id))
        await wait_until_blocked(engine)
        await asyncio.sleep(1.1)
        if sends_location:
            await place_rider(redis, settings, rider, 1)

    assert (await waiting).status_code == expected
    assert "Acceptance retried" in caplog.messages
    is_assigned = (await load_order(engine, order_id)).rider_id == rider
    assert is_assigned is sends_location


# --- Acceptance and dispatch worker ---


# Checks both sequences around the end of an offer.
@pytest.mark.parametrize("first", ["rider", "worker"])
async def test_expiry_and_acceptance_never_both_happen(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    first: str,
) -> None:
    """The deadline passes while both wait for the order. Nobody gets it."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider], seconds_left=1)
    await make_due(engine, order_id)
    dispatcher = make_dispatcher(engine, redis, settings)
    actions = {
        "rider": lambda: accept(client, rider, offer_id),
        "worker": lambda: dispatcher.process_due_jobs(stop),
    }

    async with locked(engine, Order, order_id):
        tasks = {}
        for name in sorted(actions, key=lambda name: name != first):
            tasks[name] = asyncio.create_task(actions[name]())
            await wait_until_blocked(engine, len(tasks))
        await asyncio.sleep(1.1)
    await asyncio.gather(*tasks.values())

    assert tasks["rider"].result().status_code == 409
    [offer] = await load_offers(engine, order_id)
    assert offer.status is OfferStatus.EXPIRED
    assert (await load_order(engine, order_id)).rider_id is None
    assert (await load_job(engine, order_id)).finished_at is None


# Checks a worker that looks at the job at the moment of acceptance.
@pytest.mark.parametrize("first", ["rider", "worker"])
async def test_worker_and_acceptance_of_a_valid_offer(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    first: str,
) -> None:
    """The rider wins whoever comes first, and no further round begins."""
    rider, _ = await add_riders(engine, redis, settings, [1, 1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    await make_due(engine, order_id)
    dispatcher = make_dispatcher(engine, redis, settings)
    actions = {
        "rider": lambda: accept(client, rider, offer_id),
        "worker": lambda: dispatcher.process_due_jobs(stop),
    }

    async with locked(engine, Order, order_id):
        tasks = {}
        for name in sorted(actions, key=lambda name: name != first):
            tasks[name] = asyncio.create_task(actions[name]())
            await wait_until_blocked(engine, len(tasks))
    await asyncio.gather(*tasks.values())

    assert tasks["rider"].result().status_code == 200
    [offer] = await load_offers(engine, order_id)
    assert (offer.id, offer.status) == (offer_id, OfferStatus.ACCEPTED)
    assert (await load_order(engine, order_id)).dispatch_status is (
        DispatchStatus.ASSIGNED
    )
    job = await load_job(engine, order_id)
    assert (job.finished_at is not None, job.claim_token) == (True, None)
    assert not await dispatcher.process_due_jobs(stop)


# Checks a worker that is in the middle of a search.
async def test_searching_worker_cannot_offer_an_assigned_order(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The worker still owns the job when the rider accepts, but not afterwards."""
    rider, _ = await add_riders(engine, redis, settings, [1, 1])
    order_id = await add_job(engine)
    answers = []

    # Another worker made an offer, and its rider accepts at once.
    async def offer_and_accept() -> None:
        """Create a valid offer and accept it through the API."""
        assert (await load_job(engine, order_id)).claim_token is not None
        offer = RiderOffer(
            id=uuid.uuid4(),
            order_id=order_id,
            rider_id=rider,
            expires_at=func.now() + timedelta(seconds=30),
        )
        async with AsyncSession(engine) as session, session.begin():
            session.add(offer)
            offer_id = offer.id
        answers.append(await accept(client, rider, offer_id))

    interrupt_search(monkeypatch, offer_and_accept)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert codes(answers) == [200]
    assert "Claim lost, result not recorded" in caplog.messages
    [offer] = await load_offers(engine, order_id)
    assert offer.status is OfferStatus.ACCEPTED
    order = await load_order(engine, order_id)
    assert (order.rider_id, order.dispatch_status) == (rider, DispatchStatus.ASSIGNED)
    assert (await load_job(engine, order_id)).offer_round == 0


# Checks a worker that claimed the job just before the acceptance.
async def test_acceptance_ends_the_claim_of_a_worker(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Its token is worthless afterwards, so it can change nothing."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    await make_due(engine, order_id)
    token = uuid.uuid4()
    async with AsyncSession(engine) as session, session.begin():
        [job] = await DispatchJobRepository(session).claim(
            token, 10, timedelta(seconds=30)
        )

    assert (await accept(client, rider, offer_id)).status_code == 200

    async with AsyncSession(engine) as session, session.begin():
        jobs = DispatchJobRepository(session)
        assert await jobs.lock_claimed_job(job.id, token) is None
        await jobs.release([job.id], token)
    after = await load_job(engine, order_id)
    assert (after.finished_at is not None, after.claim_token) == (True, None)


# Checks messages that arrive again much later.
@pytest.mark.parametrize("status", ["ASSIGNED", "DELIVERED"])
async def test_repeated_message_does_not_restart_dispatch(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    status: str,
) -> None:
    """The message is confirmed, and neither job nor offers change."""
    rider, _ = await add_riders(engine, redis, settings, [1, 1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    await accept(client, rider, offer_id)
    if status == "DELIVERED":
        async with AsyncSession(engine) as session, session.begin():
            order = await session.get_one(Order, order_id)
            order.current_status = OrderStatus.DELIVERED
            order.dispatch_status = DispatchStatus.COMPLETED
    before = await load_state(engine, order_id)
    order, job = await load_order(engine, order_id), await load_job(engine, order_id)
    message = DispatchMessage(
        event_id=job.event_id,
        event_type="ORDER_READY_FOR_DISPATCH",
        order_id=order_id,
        restaurant_id=order.restaurant_id,
        created_at=job.created_at,
    )

    for _ in range(2):
        await send_message(redis, settings, message)
    await make_consumer(engine, redis, settings).consume(stop)

    assert not await make_dispatcher(engine, redis, settings).process_due_jobs(stop)
    assert await load_state(engine, order_id) == before
    assert await load_pending(redis, settings) == {}


# --- Deadlocks and time limits ---


# Checks the rule that everyone relies on.
async def test_locks_are_taken_in_the_agreed_sequence(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The dispatch worker uses the same one. Any other could cause deadlocks."""
    [rider] = await add_riders(engine, redis, settings, [1])
    _, [offer_id] = await offer_order(engine, [rider])
    service = OfferAcceptanceService(
        create_session_factory(engine),
        make_repository(redis, settings),
        create_tracking_notifier(settings, redis),
        5,
    )
    tables = []

    # Notes which table a locking statement reads.
    def note_lock(_connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        """Remember the table of a statement that locks rows.

        Args:
            _connection: Not needed.
            _cursor: Not needed.
            statement: SQL text.
            *_: Not needed.
        """
        if "FOR UPDATE" in statement:
            tables.append(re.search(r"FROM (\w+)", statement)[1])

    sqlalchemy_event.listen(engine.sync_engine, "before_cursor_execute", note_lock)
    await service.accept_offer(Actor(id=rider, role=ActorRole.RIDER), rider, offer_id)

    assert tables == ["orders", "dispatch_jobs", "rider_offers", "riders"]


# Checks a real deadlock with someone who ignores the protocol.
async def test_deadlock_victim_tries_again(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PostgreSQL ends one transaction. The rider notices only a delay.

    The other transaction locks the rider first and the order second, which is
    exactly the wrong way round.
    """
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])

    async with AsyncSession(engine) as session, session.begin():
        # The acceptance starts to wait first, so PostgreSQL chooses it.
        await session.execute(text("SET LOCAL deadlock_timeout = '10s'"))
        await session.get_one(Rider, rider, with_for_update=True)
        waiting = asyncio.create_task(accept(client, rider, offer_id))
        await wait_until_blocked(engine)
        await session.get_one(Order, order_id, with_for_update=True)

    assert (await waiting).status_code == 200
    [retry] = [r for r in caplog.records if r.message == "Acceptance retried"]
    assert (retry.attempt, retry.order_id) == (1, str(order_id))
    assert await count_active_orders(engine, rider) == 1


# Checks that attempts are limited.
async def test_attempts_are_limited(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If Redis always says "offline in a moment", we give up with 503."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)
    attempts = 0

    # Reports a presence that has just ended.
    async def find_ended_presence(*_arguments: Any) -> float:
        """Count the attempt and return a moment in the past."""
        nonlocal attempts
        attempts += 1
        return time.monotonic() - 1

    monkeypatch.setattr(
        OfferAcceptanceService, "_find_online_deadline", find_ended_presence
    )
    response = await accept(client, rider, offer_id)

    assert (response.status_code, attempts) == (503, MAX_ATTEMPTS)
    assert await load_state(engine, order_id) == before


# Checks a lock that is held for too long.
async def test_waiting_for_a_lock_is_limited(
    client: AsyncClient, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The request ends with 503 and leaves neither changes nor locks behind."""
    [rider] = await add_riders(engine, redis, settings, [1])
    order_id, [offer_id] = await offer_order(engine, [rider])
    before = await load_state(engine, order_id)
    impatient = settings.model_copy(update={"offer_acceptance_timeout_seconds": 0.5})

    async with (
        open_started_client(create_app(impatient)) as impatient_client,
        locked(engine, Rider, rider),
    ):
        started_at = time.monotonic()
        response = await accept(impatient_client, rider, offer_id)
        duration = time.monotonic() - started_at
        # The order was locked by the request. It must be free again.
        async with asyncio.timeout(2), locked(engine, Order, order_id):
            pass

    assert response.status_code == 503
    assert 0.4 < duration < 2
    assert await load_state(engine, order_id) == before
    assert (await accept(client, rider, offer_id)).status_code == 200


# Checks the setting that the capacity check depends on.
async def test_each_statement_sees_the_latest_commits(engine: AsyncEngine) -> None:
    """With a stricter isolation, the count could miss a new assignment."""
    async with engine.connect() as connection:
        level = await connection.scalar(text("SHOW transaction_isolation"))

    assert level == "read committed"
