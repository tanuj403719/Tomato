"""Tests of offering orders to riders, with real PostgreSQL and Redis.

Time passes only when a test says so. See ``pass_time``.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.exceptions.dispatch import RedisUnavailableError
from app.models import DispatchJob, Order
from app.models.enums import (
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    RiderAvailability,
)
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.rider_offers import RiderOfferRepository
from tests.integration.database import wait_until_blocked
from tests.integration.dispatch import (
    add_job,
    interrupt_search,
    load_job,
    load_offers,
    load_order,
    make_dispatcher,
    make_due,
    pass_time,
    seconds_until_due,
)
from tests.integration.rider_locations import (
    add_orders,
    add_riders,
    age_rider,
    make_repository,
    place_rider,
)
from tests.integration.workers import breakable_redis

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_jobs")]

LEASE = timedelta(seconds=30)
PENDING, EXPIRED = OfferStatus.PENDING, OfferStatus.EXPIRED


# Asks three riders at once instead of one.
@pytest.fixture
def parallel_settings(settings: Settings) -> Settings:
    """Return settings for parallel offers.

    Args:
        settings: Settings with the test database and Redis prefix.
    """
    return settings.model_copy(update={"dispatch_offer_batch_size": 3})


# Shortens the comparison of offers.
async def offered_riders(
    engine: AsyncEngine, order_id: uuid.UUID, status: OfferStatus | None = None
) -> list[uuid.UUID]:
    """Return the riders who were asked, the oldest round first.

    Args:
        engine: Engine connected to the test database.
        order_id: Order that was offered.
        status: Only offers with this status, or all when omitted.
    """
    offers = await load_offers(engine, order_id)
    return [offer.rider_id for offer in offers if status in (None, offer.status)]


# Gives an order away without the acceptance API, so the dispatcher is tested alone.
async def assign(
    engine: AsyncEngine,
    order_id: uuid.UUID,
    rider_id: uuid.UUID,
    status: OrderStatus = OrderStatus.READY,
    dispatch_status: DispatchStatus = DispatchStatus.ASSIGNED,
) -> None:
    """Give an order to a rider directly in the database.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to change.
        rider_id: Its new rider.
        status: Its new order status.
        dispatch_status: Its new dispatch status.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id == order_id)
            .values(
                rider_id=rider_id,
                current_status=status,
                dispatch_status=dispatch_status,
            )
        )


# --- Choosing riders ---


# Checks one sequential round completely.
async def test_nearest_rider_gets_one_offer(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One rider is asked for 30 seconds, and nobody is assigned."""
    order_id = await add_job(engine)
    _, nearest, _ = await add_riders(engine, redis, settings, [2, 0.5, 1])

    with caplog.at_level(logging.INFO, logger="app"):
        assert await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    [offer] = await load_offers(engine, order_id)
    assert (offer.rider_id, offer.status) == (nearest, PENDING)
    assert offer.expires_at - offer.offered_at == timedelta(seconds=30)
    assert offer.responded_at is None
    order = await load_order(engine, order_id)
    assert order.dispatch_status is DispatchStatus.OFFER_PENDING
    assert order.current_status is OrderStatus.READY
    assert order.rider_id is None
    job = await load_job(engine, order_id)
    assert (job.offer_round, job.claim_token) == (1, None)
    # The job sleeps until exactly the moment when the offer ends.
    assert job.available_at == offer.expires_at
    assert [r.message for r in caplog.records] == [
        "Nearby search completed",
        "Rider offers created",
    ]
    assert caplog.records[1].offer_ids == str(offer.id)
    assert caplog.records[1].rider_ids == str(nearest)
    # Nothing more is due now.
    assert not await make_dispatcher(engine, redis, settings).process_due_jobs(stop)


# Checks everybody who must not be asked.
async def test_unsuitable_riders_are_not_asked(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Offline, full, busy, unknown and distant riders are passed over."""
    order_id = await add_job(engine)
    [offline, full, suitable] = await add_riders(
        engine, redis, settings, [0.1, 0.2, 1], capacity=1
    )
    await age_rider(redis, settings, offline, 61)
    await add_orders(engine, full, 1)
    await add_riders(
        engine, redis, settings, [0.3], availability_status=RiderAvailability.BUSY
    )
    await place_rider(redis, settings, uuid.uuid4(), 0.4)
    await add_riders(engine, redis, settings, [3.1])
    many = settings.model_copy(update={"dispatch_offer_batch_size": 10})

    await make_dispatcher(engine, redis, many).process_due_jobs(stop)

    assert await offered_riders(engine, order_id) == [suitable]


# Checks where the search takes place.
async def test_riders_near_the_customer_are_not_asked(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The distance to the restaurant counts, because the food is there."""
    order_id = await add_job(engine)
    order = await load_order(engine, order_id)
    [near_customer, near_restaurant] = await add_riders(
        engine, redis, settings, [1, 2.9]
    )
    await make_repository(redis, settings).save(
        near_customer,
        order.delivery_latitude,
        order.delivery_longitude,
        add_unknown=False,
    )

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert await offered_riders(engine, order_id) == [near_restaurant]


# Checks one parallel round.
@pytest.mark.parametrize(("available", "expected"), [(5, 3), (3, 3), (2, 2)])
async def test_parallel_round_asks_up_to_three_riders(
    engine: AsyncEngine,
    redis: Redis,
    parallel_settings: Settings,
    stop: asyncio.Event,
    available: int,
    expected: int,
) -> None:
    """The nearest riders are asked together, with the same deadline."""
    order_id = await add_job(engine)
    riders = await add_riders(
        engine, redis, parallel_settings, [0.5 * n for n in range(1, available + 1)]
    )

    await make_dispatcher(engine, redis, parallel_settings).process_due_jobs(stop)

    offers = await load_offers(engine, order_id)
    assert {offer.rider_id for offer in offers} == set(riders[:expected])
    assert len(offers) == expected
    assert len({(offer.offered_at, offer.expires_at) for offer in offers}) == 1
    assert (await load_job(engine, order_id)).offer_round == 1
    assert (await load_order(engine, order_id)).rider_id is None


# Checks that a question does not fill a rider's bag.
async def test_pending_offers_do_not_use_capacity(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A rider with room for one order can be asked about two."""
    order_ids = [await add_job(engine) for _ in range(2)]
    [rider] = await add_riders(engine, redis, settings, [1], capacity=1)

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    for order_id in order_ids:
        assert await offered_riders(engine, order_id, PENDING) == [rider]


# --- No rider ---


# Checks the difference between "nobody" and "failed".
async def test_missing_rider_schedules_another_search(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The order keeps searching, and a rider who appears later is asked."""
    order_id = await add_job(engine)
    dispatcher = make_dispatcher(engine, redis, settings)

    with caplog.at_level(logging.INFO, logger="app"):
        await dispatcher.process_due_jobs(stop)

    assert await load_offers(engine, order_id) == []
    job = await load_job(engine, order_id)
    assert (job.offer_round, job.failure_count, job.last_error) == (0, 0, None)
    assert 3 < await seconds_until_due(engine, order_id) <= 5
    order = await load_order(engine, order_id)
    assert order.dispatch_status is DispatchStatus.SEARCHING
    assert "No rider found, retry scheduled" in caplog.messages

    [rider] = await add_riders(engine, redis, settings, [1])
    assert not await dispatcher.process_due_jobs(stop)  # Not before the retry time.
    await pass_time(engine, order_id, 5)
    await dispatcher.process_due_jobs(stop)
    assert await offered_riders(engine, order_id) == [rider]


# --- Expiry ---


# Checks both sides of the deadline.
async def test_offer_expires_only_after_its_deadline(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After 25 seconds nothing happens; after 31 the next rider is asked."""
    order_id = await add_job(engine)
    first, second = await add_riders(engine, redis, settings, [1, 2])
    dispatcher = make_dispatcher(engine, redis, settings)
    await dispatcher.process_due_jobs(stop)

    await pass_time(engine, order_id, 25)
    assert not await dispatcher.process_due_jobs(stop)
    # Even if a worker looks at the job too early, the offer stays valid.
    [before] = await load_offers(engine, order_id)
    await make_due(engine, order_id)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app"):
        assert await dispatcher.process_due_jobs(stop)
    assert "Nearby search completed" not in caplog.messages
    [offer] = await load_offers(engine, order_id)
    assert (offer.status, offer.expires_at) == (PENDING, before.expires_at)
    assert (await load_job(engine, order_id)).available_at == offer.expires_at

    await pass_time(engine, order_id, 6)
    with caplog.at_level(logging.INFO, logger="app"):
        await dispatcher.process_due_jobs(stop)
    # The old offer is kept as history.
    assert await offered_riders(engine, order_id, EXPIRED) == [first]
    assert await offered_riders(engine, order_id, PENDING) == [second]
    [expired] = [r for r in caplog.records if r.message == "Rider offer expired"]
    assert (expired.offer_id, expired.rider_id) == (str(offer.id), str(first))
    assert (await load_job(engine, order_id)).offer_round == 2


# Checks what happens after everyone was asked.
async def test_riders_are_asked_again_after_a_pause(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """New riders come first; the others get 30 seconds of rest."""
    order_id = await add_job(engine)
    near, far = await add_riders(engine, redis, settings, [1, 2])
    dispatcher = make_dispatcher(engine, redis, settings)
    await dispatcher.process_due_jobs(stop)
    await pass_time(engine, order_id, 31)
    await dispatcher.process_due_jobs(stop)
    await pass_time(engine, order_id, 20)
    # A new rider is preferred to one who has already been silent.
    [new] = await add_riders(engine, redis, settings, [2.9])
    await pass_time(engine, order_id, 11)
    await dispatcher.process_due_jobs(stop)
    assert await offered_riders(engine, order_id) == [near, far, new]

    # Now everyone was asked. The nearest one has rested for long enough.
    await pass_time(engine, order_id, 31)
    await dispatcher.process_due_jobs(stop)

    assert await offered_riders(engine, order_id) == [near, far, new, near]
    assert await offered_riders(engine, order_id, PENDING) == [near]


# Checks a restaurant with a single rider.
async def test_single_rider_is_not_asked_nonstop(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Right after the first offer there is nobody, and later there is."""
    order_id = await add_job(engine)
    [rider] = await add_riders(engine, redis, settings, [1])
    dispatcher = make_dispatcher(engine, redis, settings)
    await dispatcher.process_due_jobs(stop)

    await pass_time(engine, order_id, 31)
    await dispatcher.process_due_jobs(stop)
    assert await offered_riders(engine, order_id, PENDING) == []
    order = await load_order(engine, order_id)
    assert order.dispatch_status is DispatchStatus.SEARCHING

    await pass_time(engine, order_id, 30)
    await dispatcher.process_due_jobs(stop)
    assert await offered_riders(engine, order_id, PENDING) == [rider]


# Checks the second round of parallel offers.
async def test_parallel_round_is_filled_with_rested_riders(
    engine: AsyncEngine,
    redis: Redis,
    parallel_settings: Settings,
    stop: asyncio.Event,
) -> None:
    """One new rider and two rested ones make three offers."""
    order_id = await add_job(engine)
    riders = await add_riders(engine, redis, parallel_settings, [0.5, 1, 1.5, 2])
    dispatcher = make_dispatcher(engine, redis, parallel_settings)
    await dispatcher.process_due_jobs(stop)

    await pass_time(engine, order_id, 61)
    await dispatcher.process_due_jobs(stop)

    assert set(await offered_riders(engine, order_id, EXPIRED)) == set(riders[:3])
    second_round = await offered_riders(engine, order_id, PENDING)
    assert len(second_round) == 3
    assert set(second_round) == {riders[3], riders[0], riders[1]}


# Checks that many former riders do not hide others.
async def test_asked_riders_do_not_hide_farther_ones(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """After six silent riders, the seventh is found."""
    order_id = await add_job(engine)
    riders = await add_riders(
        engine, redis, settings, [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 2.9]
    )
    six = settings.model_copy(update={"dispatch_offer_batch_size": 6})
    await make_dispatcher(engine, redis, six).process_due_jobs(stop)
    await pass_time(engine, order_id, 31)

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert await offered_riders(engine, order_id, PENDING) == [riders[-1]]


# Checks a worker that starts while an offer is open.
async def test_restart_does_not_extend_an_offer(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The deadline is in PostgreSQL, so a new worker continues with it."""
    order_id = await add_job(engine)
    await add_riders(engine, redis, settings, [1])
    await make_dispatcher(engine, redis, settings, "old").process_due_jobs(stop)
    [before] = await load_offers(engine, order_id)

    restarted = make_dispatcher(engine, redis, settings, "new")
    assert not await restarted.process_due_jobs(stop)
    [after] = await load_offers(engine, order_id)
    assert (after.status, after.expires_at) == (PENDING, before.expires_at)

    await pass_time(engine, order_id, 31)
    await restarted.process_due_jobs(stop)
    assert await offered_riders(engine, order_id, EXPIRED) == [before.rider_id]


# Checks which clock decides, and when it is read.
async def test_riders_get_the_full_time_despite_waiting_for_a_lock(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 30 seconds begin after the wait and not with the transaction."""
    order_id = await add_job(engine)
    await add_riders(engine, redis, settings, [1])
    released_at: list[datetime] = []
    is_locked = asyncio.Event()

    # Occupies the order for a while.
    async def hold_lock() -> None:
        """Lock the order until the dispatcher has waited for it."""
        async with AsyncSession(engine) as session, session.begin():
            await session.get_one(Order, order_id, with_for_update=True)
            is_locked.set()
            await wait_until_blocked(engine)
            await asyncio.sleep(0.3)
            released_at.append(await session.scalar(select(func.clock_timestamp())))

    async with asyncio.TaskGroup() as tasks:
        # Starts the competing transaction during the search.
        async def lock_order() -> None:
            """Return once the order is locked."""
            tasks.create_task(hold_lock())
            await is_locked.wait()

        interrupt_search(monkeypatch, lock_order)
        await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    [offer] = await load_offers(engine, order_id)
    assert offer.offered_at > released_at[0]
    assert offer.expires_at - offer.offered_at == timedelta(seconds=30)


# --- Orders that need no rider any more ---


# Checks an order that was assigned or ended before the job was due.
@pytest.mark.parametrize(
    ("status", "dispatch_status"),
    [
        (OrderStatus.READY, DispatchStatus.ASSIGNED),
        (OrderStatus.PICKED_UP, DispatchStatus.ASSIGNED),
        (OrderStatus.DELIVERED, DispatchStatus.COMPLETED),
    ],
)
async def test_assigned_order_is_not_offered_again(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    status: OrderStatus,
    dispatch_status: DispatchStatus,
) -> None:
    """The job ends, overdue offers expire, and the order is untouched."""
    order_id = await add_job(engine)
    first, _ = await add_riders(engine, redis, settings, [1, 2])
    dispatcher = make_dispatcher(engine, redis, settings)
    await dispatcher.process_due_jobs(stop)
    await assign(engine, order_id, first, status, dispatch_status)
    before = await load_order(engine, order_id)

    await pass_time(engine, order_id, 31)
    await dispatcher.process_due_jobs(stop)

    assert await offered_riders(engine, order_id) == [first]
    assert await offered_riders(engine, order_id, EXPIRED) == [first]
    assert (await load_job(engine, order_id)).finished_at is not None
    assert (await load_order(engine, order_id)).updated_at == before.updated_at
    await make_due(engine, order_id)
    assert not await dispatcher.process_due_jobs(stop)


# Checks the moment between the search and the offers.
async def test_order_assigned_during_the_search_gets_no_offers(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second transaction checks the order again. Nothing was locked."""
    order_id = await add_job(engine)
    [rider] = await add_riders(engine, redis, settings, [1])
    # This would wait for ever if the dispatcher held a lock while searching.
    interrupt_search(monkeypatch, lambda: assign(engine, order_id, rider))

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert await load_offers(engine, order_id) == []
    assert (await load_job(engine, order_id)).finished_at is not None
    order = await load_order(engine, order_id)
    assert order.dispatch_status is DispatchStatus.ASSIGNED


# --- Several workers ---


# Checks many schedulers and many jobs.
async def test_concurrent_schedulers_create_one_round_per_order(
    engine: AsyncEngine, redis: Redis, parallel_settings: Settings, stop: asyncio.Event
) -> None:
    """Four workers share 20 jobs, and each order has one round of three."""
    order_ids = [await add_job(engine) for _ in range(20)]
    await add_riders(engine, redis, parallel_settings, [0.5, 1, 1.5, 2])
    small = parallel_settings.model_copy(update={"dispatch_job_batch_size": 3})
    rounds = dict.fromkeys(range(4), 0)

    # Works until nothing is due.
    async def work(number: int) -> None:
        """Run one scheduler.

        Args:
            number: Number of the scheduler.
        """
        dispatcher = make_dispatcher(engine, redis, small, str(number))
        while await dispatcher.process_due_jobs(stop):
            rounds[number] += 1

    await asyncio.gather(*(work(number) for number in rounds))

    for order_id in order_ids:
        assert len(await load_offers(engine, order_id)) == 3
        assert (await load_job(engine, order_id)).offer_round == 1
    assert all(count > 0 for count in rounds.values())


# Checks two workers that look for work at the same moment.
async def test_claims_pass_over_locked_jobs(engine: AsyncEngine) -> None:
    """The second worker gets the next job at once instead of waiting."""
    first, second = [await add_job(engine) for _ in range(2)]
    async with (
        AsyncSession(engine) as one,
        AsyncSession(engine) as two,
        asyncio.timeout(3),
    ):
        # Neither transaction has ended when the other one claims.
        [by_one] = await DispatchJobRepository(one).claim(uuid.uuid4(), 1, LEASE)
        by_two = await DispatchJobRepository(two).claim(uuid.uuid4(), 10, LEASE)

    assert by_one.order_id == first
    assert [job.order_id for job in by_two] == [second]


# Checks a worker that was too slow.
async def test_former_owner_cannot_create_offers(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While it searches, another worker recovers the job and does the work."""
    order_id = await add_job(engine)
    near, _ = await add_riders(engine, redis, settings, [1, 2])
    other = make_dispatcher(engine, redis, settings, "other")

    # Ends the first claim and lets another worker act.
    async def take_over() -> None:
        """Let the claim end, and create the offers with another worker."""
        await make_due(engine, order_id)
        await other.process_due_jobs(stop)

    interrupt_search(monkeypatch, take_over)

    with caplog.at_level(logging.INFO, logger="app"):
        await make_dispatcher(engine, redis, settings, "slow").process_due_jobs(stop)

    assert await offered_riders(engine, order_id) == [near]
    job = await load_job(engine, order_id)
    assert (job.offer_round, job.claim_token) == (1, None)
    assert caplog.messages.count("Rider offers created") == 1
    [recovered] = [r for r in caplog.records if r.message == "Expired claim recovered"]
    [lost] = [
        r for r in caplog.records if r.message == "Claim lost, result not recorded"
    ]
    assert (recovered.worker, lost.worker) == ("other", "slow")


# Checks a former owner whose search failed.
async def test_former_owner_cannot_record_a_failure(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Every change with an old token finds no job."""
    order_id = await add_job(engine)
    old, new = uuid.uuid4(), uuid.uuid4()
    async with AsyncSession(engine) as session, session.begin():
        [claimed] = await DispatchJobRepository(session).claim(old, 10, LEASE)
    await make_due(engine, order_id)
    async with AsyncSession(engine) as session, session.begin():
        [again] = await DispatchJobRepository(session).claim(new, 10, LEASE)
    assert (claimed.was_abandoned, again.was_abandoned) == (False, True)

    async with AsyncSession(engine) as session, session.begin():
        jobs = DispatchJobRepository(session)
        assert await jobs.lock_claimed_job(claimed.id, old) is None
        await jobs.release([claimed.id], old)

    assert (await load_job(engine, order_id)).claim_token == new
    assert await seconds_until_due(engine, order_id) > 25


# Checks a crash after claiming.
async def test_abandoned_claim_is_recovered(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The job is reserved for 30 seconds, then anyone may take it."""
    order_id = await add_job(engine)
    [rider] = await add_riders(engine, redis, settings, [1])
    async with AsyncSession(engine) as session, session.begin():
        await DispatchJobRepository(session).claim(uuid.uuid4(), 10, LEASE)
    dispatcher = make_dispatcher(engine, redis, settings)

    assert not await dispatcher.process_due_jobs(stop)
    await pass_time(engine, order_id, 31)
    assert await dispatcher.process_due_jobs(stop)

    assert "Expired claim recovered" in caplog.messages
    assert await offered_riders(engine, order_id) == [rider]


# Checks offers that appear while we search.
async def test_competing_round_is_not_added(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid offers of another round are respected, whoever created them."""
    order_id = await add_job(engine)
    _, far = await add_riders(engine, redis, settings, [1, 2])

    # Creates an offer without touching the job.
    async def add_offer() -> None:
        """Offer the order to the farther rider."""
        async with AsyncSession(engine) as session, session.begin():
            now = await DispatchJobRepository(session).current_time()
            await RiderOfferRepository(session).add_offers(
                order_id, [far], now, now + LEASE
            )

    interrupt_search(monkeypatch, add_offer)

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    [offer] = await load_offers(engine, order_id)
    assert offer.rider_id == far
    assert (await load_job(engine, order_id)).available_at == offer.expires_at


# --- Failures ---


# Checks an outage of Redis and the time after it.
@pytest.mark.parametrize("failure", ["stopped", "frozen"])
async def test_redis_outage_is_not_an_empty_result(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    failure: str,
) -> None:
    """The tried job gets a retry time, the others stay due, and none is lost."""
    first = await add_job(engine)
    second = await add_job(engine)
    [rider] = await add_riders(engine, redis, settings, [1])
    hurried = settings.model_copy(update={"dispatch_operation_timeout_seconds": 1})
    async with breakable_redis(hurried) as (proxy, client):
        dispatcher = make_dispatcher(engine, client, hurried)
        await client.ping()
        if failure == "stopped":
            await proxy.stop()
        else:
            proxy.freeze()

        with pytest.raises(RedisUnavailableError):
            await dispatcher.process_due_jobs(stop)

        job = await load_job(engine, first)
        assert (job.failure_count, job.claim_token) == (1, None)
        assert job.last_error in ("ConnectionError", "TimeoutError")
        assert 0 < await seconds_until_due(engine, first) <= 1
        untried = await load_job(engine, second)
        assert (untried.failure_count, untried.claim_token) == (0, None)
        assert await seconds_until_due(engine, second) <= 0

        if failure == "stopped":
            await proxy.start()
        else:
            proxy.unfreeze()
        await make_due(engine, first)
        await dispatcher.process_due_jobs(stop)

    for order_id in (first, second):
        assert await offered_riders(engine, order_id) == [rider]
        assert (await load_job(engine, order_id)).failure_count == 0


# Checks that a round is complete or absent.
async def test_failed_round_leaves_no_offers(
    engine: AsyncEngine,
    redis: Redis,
    parallel_settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an unexpected error, other jobs continue and this one is retried."""
    failing, healthy = [await add_job(engine) for _ in range(2)]
    await add_riders(engine, redis, parallel_settings, [0.5, 1, 1.5])
    real_schedule = DispatchJobRepository.schedule

    # Contains a mistake that only one order triggers.
    async def schedule_or_fail(
        repository: DispatchJobRepository, job: DispatchJob, due_at: datetime
    ) -> None:
        """Fail after the offers of the unlucky order were inserted.

        Args:
            repository: Repository that was called.
            job: Job to schedule.
            due_at: Time of the next step.

        Raises:
            RuntimeError: For one order.
        """
        if job.order_id == failing:
            raise RuntimeError("bug")
        await real_schedule(repository, job, due_at)

    with monkeypatch.context() as patch:
        patch.setattr(DispatchJobRepository, "schedule", schedule_or_fail)
        await make_dispatcher(engine, redis, parallel_settings).process_due_jobs(stop)

    assert await load_offers(engine, failing) == []
    order = await load_order(engine, failing)
    assert order.dispatch_status is DispatchStatus.SEARCHING
    job = await load_job(engine, failing)
    assert (job.failure_count, job.last_error) == (1, "RuntimeError")
    assert len(await load_offers(engine, healthy)) == 3


# Stands in for a lost connection.
async def lose_connection(*_arguments: Any) -> None:
    """Raise an error instead of asking PostgreSQL.

    Raises:
        ConnectionResetError: Always.
    """
    raise ConnectionResetError


# Checks a short problem of PostgreSQL.
async def test_postgres_hiccup_costs_no_waiting_time(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The error is reported, and all claimed jobs are due again at once."""
    order_id, other_id = await add_job(engine), await add_job(engine)
    await add_riders(engine, redis, settings, [1])

    dispatcher = make_dispatcher(engine, redis, settings)
    with monkeypatch.context() as patch:
        patch.setattr(RiderOfferRepository, "add_offers", lose_connection)
        with pytest.raises(ConnectionResetError):
            await dispatcher.process_due_jobs(stop)
    for job_id in (order_id, other_id):
        assert (await load_job(engine, job_id)).claim_token is None
        assert await seconds_until_due(engine, job_id) <= 0
        assert await load_offers(engine, job_id) == []

    await dispatcher.process_due_jobs(stop)
    assert len(await load_offers(engine, order_id)) == 1
    assert len(await load_offers(engine, other_id)) == 1


# Checks a longer outage of PostgreSQL.
async def test_postgres_outage_leaves_a_claim_that_ends(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the job cannot be given back either, the first error is reported."""
    order_id = await add_job(engine)
    await add_riders(engine, redis, settings, [1])

    # Fails too, but with another error.
    async def fail_again(*_arguments: Any) -> None:
        """Raise an error instead of giving the job back.

        Raises:
            TimeoutError: Always.
        """
        raise TimeoutError

    dispatcher = make_dispatcher(engine, redis, settings)
    with monkeypatch.context() as patch:
        patch.setattr(RiderOfferRepository, "add_offers", lose_connection)
        patch.setattr(DispatchJobRepository, "release", fail_again)
        with pytest.raises(ConnectionResetError):
            await dispatcher.process_due_jobs(stop)
    assert "Jobs not released, waiting for the end of the claim" in caplog.messages
    assert (await load_job(engine, order_id)).claim_token is not None
    assert await load_offers(engine, order_id) == []

    await make_due(engine, order_id)
    await dispatcher.process_due_jobs(stop)
    assert len(await load_offers(engine, order_id)) == 1


# Checks an answer that is lost after everything was saved.
async def test_lost_confirmation_does_not_repeat_the_offers(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The job is not made due again if the failed transaction was saved after all."""
    order_id = await add_job(engine)
    await add_riders(engine, redis, settings, [1])
    dispatcher = make_dispatcher(engine, redis, settings)
    real_save = dispatcher._save_offers

    # Saves the offers, then loses the connection.
    async def save_and_fail(*arguments: Any) -> None:
        """Raise an error after the commit.

        Raises:
            ConnectionResetError: Always.
        """
        await real_save(*arguments)
        raise ConnectionResetError

    monkeypatch.setattr(dispatcher, "_save_offers", save_and_fail)
    with pytest.raises(ConnectionResetError):
        await dispatcher.process_due_jobs(stop)

    [offer] = await load_offers(engine, order_id)
    assert (await load_job(engine, order_id)).available_at == offer.expires_at
    assert not await dispatcher.process_due_jobs(stop)


# Checks a request to stop in the middle of a batch.
async def test_stopping_gives_back_the_other_jobs(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The current job is completed, and the others are due at once."""
    first, *others = [await add_job(engine) for _ in range(3)]
    await add_riders(engine, redis, settings, [1])

    # Requests the stop during the search.
    async def request_stop() -> None:
        """Set the flag."""
        stop.set()

    interrupt_search(monkeypatch, request_stop)

    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    assert len(await load_offers(engine, first)) == 1
    for order_id in others:
        assert await load_offers(engine, order_id) == []
        assert (await load_job(engine, order_id)).claim_token is None
        assert await seconds_until_due(engine, order_id) <= 0


# --- Database load ---


# Checks that finished jobs do not slow down the search for due ones.
async def test_claiming_uses_the_index_of_unfinished_jobs(engine: AsyncEngine) -> None:
    """Among 5,000 finished jobs, only the small index is read."""
    order_id = await add_job(engine)
    statements: list[tuple[str, Any]] = []

    # Remembers the SQL that the repository really sends.
    def remember(_connection, _cursor, statement, parameters, *_rest) -> None:
        """Store a statement with its parameters."""
        statements.append((statement, parameters))

    async with engine.connect() as connection:
        # Copies of one order and event that differ only in what must be unique.
        for statement in (
            (
                "CREATE TEMP TABLE copies AS SELECT gen_random_uuid() AS order_id, "
                "gen_random_uuid() AS event_id FROM generate_series(1, 5000)"
            ),
            (
                "INSERT INTO orders (id, restaurant_id, customer_id, delivery_address, "
                "delivery_latitude, delivery_longitude, current_status, "
                "dispatch_status, payment_status, paid_at, total_amount, "
                "idempotency_key, request_fingerprint) SELECT copies.order_id, "
                "restaurant_id, customer_id, delivery_address, delivery_latitude, "
                "delivery_longitude, current_status, dispatch_status, payment_status, "
                "paid_at, total_amount, copies.order_id::text, request_fingerprint "
                "FROM orders, copies "
                f"WHERE orders.id = '{order_id}'"
            ),
            (
                "INSERT INTO outbox_events (id, order_id, event_type, payload, "
                "published_at) SELECT copies.event_id, copies.order_id, event_type, "
                "payload, now() FROM outbox_events, copies "
                f"WHERE outbox_events.order_id = '{order_id}'"
            ),
            (
                "INSERT INTO dispatch_jobs (id, order_id, event_id, finished_at) "
                "SELECT gen_random_uuid(), order_id, event_id, now() FROM copies"
            ),
            "ANALYZE dispatch_jobs",
        ):
            await connection.execute(text(statement))
        sqlalchemy_event.listen(engine.sync_engine, "before_cursor_execute", remember)
        try:
            async with AsyncSession(bind=connection) as session:
                await DispatchJobRepository(session).claim(uuid.uuid4(), 10, LEASE)
                statement, parameters = statements[0]
                explained = await (await session.connection()).exec_driver_sql(
                    f"EXPLAIN {statement}", parameters
                )
                plan = "\n".join(explained.scalars())
        finally:
            sqlalchemy_event.remove(
                engine.sync_engine, "before_cursor_execute", remember
            )
        # Nothing of this is kept.
        await connection.rollback()

    assert "ix_dispatch_jobs_available_at_unfinished" in plan
    assert "Seq Scan" not in plan
