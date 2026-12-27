"""Tests of the time a restaurant has to accept a paid order.

They use a real clock wherever the clock matters, with deadlines of less than a second.
The public demonstration keeps its two minutes.
"""

import asyncio
import signal
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient, Response
from redis.asyncio import Redis
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import Order
from app.models.enums import CancellationReason, OrderStatus, PaymentStatus
from app.repositories.orders import OrderRepository
from app.repositories.refunds import RefundRepository
from app.workers.dispatch_worker import run_worker
from tests.integration.acceptance import locked
from tests.integration.database import wait_until_blocked
from tests.integration.demo import pay
from tests.integration.dispatch import load_order
from tests.integration.operations import start_visit
from tests.integration.order_api import TestActor, load_history
from tests.integration.refunds import (
    FakeProvider,
    PaidOrder,
    add_paid_order,
    add_paid_orders,
    assert_cancelled,
    load_refund_events,
    load_refunds,
    make_refunds,
    make_timeouts,
    reject,
    send_payment,
    set_status,
)
from tests.integration.tracking import follow, serve
from tests.integration.workers import start_worker_process, through_proxy, wait_until

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_refunds")]

# Sends the answer of a restaurant.
type Answer = Callable[[AsyncClient, uuid.UUID, TestActor], Awaitable[Response]]

TIMEOUT = CancellationReason.RESTAURANT_ACCEPTANCE_TIMEOUT


# Checks that nothing was cancelled.
async def assert_waiting(engine: AsyncEngine, order: PaidOrder) -> Order:
    """Fail unless the order still waits for its restaurant. Return it.

    Args:
        engine: Engine connected to the test database.
        order: Order to look at.
    """
    saved = await load_order(engine, order.id)
    assert saved.current_status is OrderStatus.PLACED
    assert await load_refunds(engine, order.id) == []
    return saved


# --- When the clock starts ---


# Checks the beginning of the two minutes.
async def test_the_payment_starts_the_clock(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Before it, there is no deadline. Afterwards, there are exactly 120 seconds."""
    order = await add_paid_order(
        engine, None, payment_status=PaymentStatus.PENDING, paid_at=None
    )

    assert (await send_payment(client, order.id)).json() == {"status": "processed"}

    saved = await load_order(engine, order.id)
    assert saved.paid_at is not None and saved.acceptance_deadline is not None
    assert saved.acceptance_deadline - saved.paid_at == timedelta(seconds=120)


# Checks a payment sender that repeats itself.
async def test_repeated_payments_do_not_extend_the_time(client: AsyncClient) -> None:
    """The same event, another event and another click all leave the deadline alone."""
    visitor = await start_visit(client)
    order_id = await visitor.place()
    assert (await pay(client, visitor.customer, order_id)).status_code == 200
    path = f"/api/orders/{order_id}"
    first = (await client.get(path, headers=visitor.customer.headers)).json()
    await asyncio.sleep(0.05)

    event_id = f"payment_event_{uuid.uuid4().hex}"
    for _ in range(2):
        assert (await send_payment(client, order_id, event_id)).status_code == 200
    assert (await pay(client, visitor.customer, order_id)).status_code == 200

    again = (await client.get(path, headers=visitor.customer.headers)).json()
    assert again["acceptance_deadline"] == first["acceptance_deadline"]
    assert again["paid_at"] == first["paid_at"]


# Checks that a new setting does not change old promises.
async def test_each_order_keeps_its_own_deadline(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """A worker with a shorter limit still uses the deadline of the order."""
    order = await add_paid_order(engine, seconds_left=60)
    short = settings.model_copy(update={"restaurant_acceptance_timeout_seconds": 1})

    await make_timeouts(engine, redis, short).cancel_expired_orders(stop)

    await assert_waiting(engine, order)


# --- What the worker cancels ---


# Checks the main purpose.
async def test_overdue_order_is_cancelled_and_refunded(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """The order, its history and its refund change together."""
    order = await add_paid_order(engine, seconds_left=-1)

    has_more = await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)

    assert has_more is False
    saved = await assert_cancelled(engine, order.id, TIMEOUT)
    assert saved.payment_status is PaymentStatus.REFUND_PENDING
    assert saved.rejection_reason is None
    [entry] = await load_history(engine, order.id)
    assert (entry.previous_status, entry.new_status) == (
        OrderStatus.PLACED,
        OrderStatus.CANCELLED,
    )
    assert await load_refund_events(engine, order.id) == ["REQUESTED"]
    # It is too late for every answer of the restaurant.
    assert (await set_status(client, order.id, order.restaurant)).status_code == 409
    late = await reject(client, order.id, order.restaurant)
    assert late.status_code == 409
    assert late.json() == {"detail": "The time to accept this order is over"}


# Checks everything that must not be cancelled.
@pytest.mark.parametrize("situation", ["in time", "accepted", "unpaid", "no deadline"])
async def test_other_orders_are_left_alone(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    situation: str,
) -> None:
    """Only paid orders without an answer, whose own deadline has passed, are cancelled.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        stop: Signal that nobody has set.
        situation: Why the order must stay.
    """
    seconds_left, values = {
        "in time": (30, {}),
        "accepted": (-1, {"current_status": OrderStatus.ACCEPTED}),
        "unpaid": (None, {"payment_status": PaymentStatus.PENDING, "paid_at": None}),
        # Orders that were paid before this rule existed.
        "no deadline": (None, {}),
    }[situation]
    order = await add_paid_order(engine, seconds_left, **values)
    before = await load_order(engine, order.id)

    await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)

    after = await load_order(engine, order.id)
    assert after.current_status is before.current_status
    assert after.payment_status is before.payment_status
    assert await load_refunds(engine, order.id) == []


# Checks that a crowd of orders is handled in small steps.
async def test_many_overdue_orders_are_cancelled_in_batches(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Each round says whether there may be more, and the oldest come first."""
    small = settings.model_copy(update={"dispatch_job_batch_size": 2})
    service = make_timeouts(engine, redis, small)
    late, latest, later = [
        await add_paid_order(engine, seconds_left=seconds) for seconds in (-1, -9, -5)
    ]

    assert await service.cancel_expired_orders(stop) is True
    await assert_cancelled(engine, latest.id, TIMEOUT)
    await assert_cancelled(engine, later.id, TIMEOUT)
    await assert_waiting(engine, late)
    assert await service.cancel_expired_orders(stop) is False
    await assert_cancelled(engine, late.id, TIMEOUT)


# --- The exact limit ---


# Checks the worker at the very moment of the deadline.
@pytest.mark.parametrize(
    ("microseconds", "is_due"), [(-1, True), (0, True), (1, False)]
)
async def test_worker_cancels_from_the_deadline_on(
    engine: AsyncEngine, microseconds: int, is_due: bool
) -> None:
    """At the deadline itself, the order is overdue. A microsecond before, it is not.

    ``now()`` stands still within a transaction. That is what makes this test exact.

    Args:
        engine: Engine connected to the test database.
        microseconds: From now until the deadline.
        is_due: Whether the worker must find the order.
    """
    order = await add_paid_order(engine)
    async with AsyncSession(engine) as session:
        await session.execute(
            update(Order)
            .where(Order.id == order.id)
            .values(
                acceptance_deadline=func.now() + timedelta(microseconds=microseconds)
            )
        )
        found = await OrderRepository(session).lock_overdue_orders(100)
        assert (order.id in [item.id for item in found]) is is_due
        await session.rollback()


# Checks the API at the very moment of the deadline.
@pytest.mark.parametrize(("microseconds", "expected"), [(-1, 200), (0, 409), (1, 409)])
@pytest.mark.parametrize("answer", ["accept", "reject"])
async def test_restaurant_can_answer_until_the_deadline(
    client: AsyncClient,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    microseconds: int,
    expected: int,
) -> None:
    """The last microsecond before the deadline counts, the deadline itself does not.

    Together with the test above: at every moment, exactly one side may act.

    Args:
        client: Client for the application.
        engine: Engine connected to the test database.
        monkeypatch: Pytest helper that undoes the change.
        answer: What the restaurant does.
        microseconds: From the deadline until the answer.
        expected: Status of the response.
    """
    order = await add_paid_order(engine)
    deadline = (await load_order(engine, order.id)).acceptance_deadline
    assert deadline is not None

    # Stands in for the clock of PostgreSQL, which nobody can stop.
    async def tell_time(_: OrderRepository) -> datetime:
        """Return the moment that this test is about."""
        return deadline + timedelta(microseconds=microseconds)

    monkeypatch.setattr(OrderRepository, "current_time", tell_time)
    send = set_status if answer == "accept" else reject

    response = await send(client, order.id, order.restaurant)

    assert response.status_code == expected
    if expected == 409:
        assert response.json() == {"detail": "The time to accept this order is over"}
        await assert_waiting(engine, order)


# Checks that the rule does not depend on a worker.
@pytest.mark.parametrize("send", [set_status, reject])
async def test_late_answer_is_refused_before_the_worker_was_there(
    client: AsyncClient, engine: AsyncEngine, send: Answer
) -> None:
    """Even if all workers are down, nobody can accept an overdue order."""
    order = await add_paid_order(engine, seconds_left=-0.001)

    response = await send(client, order.id, order.restaurant)

    assert response.status_code == 409
    assert response.json() == {"detail": "The time to accept this order is over"}
    await assert_waiting(engine, order)


# Checks a request that is held up.
async def test_waiting_does_not_extend_the_time(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """A request that arrives in time but gets the lock too late is too late."""
    order = await add_paid_order(engine, seconds_left=0.4)
    async with locked(engine, Order, order.id):
        request = asyncio.create_task(set_status(client, order.id, order.restaurant))
        await wait_until_blocked(engine)
        await asyncio.sleep(0.5)

    assert (await request).status_code == 409
    await assert_waiting(engine, order)


# --- At the same time ---


# Checks an acceptance that is being saved while the deadline passes.
async def test_worker_passes_over_an_order_that_is_being_accepted(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The worker neither waits for the restaurant nor cancels the order afterwards."""
    accepted = await add_paid_order(engine, seconds_left=-1)
    other = await add_paid_order(engine, seconds_left=-1)
    service = make_timeouts(engine, redis, settings)
    async with locked(engine, Order, accepted.id) as session:
        # The restaurant was in time, and its transaction is not finished yet.
        async with asyncio.timeout(2):
            await service.cancel_expired_orders(stop)
        await assert_cancelled(engine, other.id, TIMEOUT)
        await session.execute(
            update(Order)
            .where(Order.id == accepted.id)
            .values(current_status=OrderStatus.ACCEPTED)
        )

    await service.cancel_expired_orders(stop)

    saved = await load_order(engine, accepted.id)
    assert saved.current_status is OrderStatus.ACCEPTED
    assert await load_refunds(engine, accepted.id) == []


# Checks the race between restaurants and the worker.
@pytest.mark.parametrize("send", [set_status, reject])
async def test_answers_and_timeouts_never_both_win(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    send: Answer,
) -> None:
    """Thirty orders pass their deadline while their restaurants are answering.

    Whatever happens, each order has one result, and only a cancelled one has a refund.

    Args:
        client: Client for the application.
        engine: Engine connected to the test database.
        redis: Client for the notifications.
        settings: Settings of the test.
        stop: Signal that nobody has set.
        send: What the restaurants do.
    """
    orders = await add_paid_orders(engine, 30, seconds_left=1)
    service = make_timeouts(engine, redis, settings)

    # Answers a little earlier or later than the others.
    async def answer(number: int, order: PaidOrder) -> int:
        """Return the status of the response.

        Args:
            number: Decides about the moment, between 0.1 and 1.8 seconds from now.
            order: Order of this restaurant.
        """
        await asyncio.sleep(0.1 + number * 0.06)
        return (await send(client, order.id, order.restaurant)).status_code

    # Looks for overdue orders without a pause.
    async def watch() -> None:
        """Play a very busy worker."""
        while True:
            await service.cancel_expired_orders(stop)
            await asyncio.sleep(0.005)

    worker = asyncio.create_task(watch())
    codes = await asyncio.gather(*(answer(*item) for item in enumerate(orders)))
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    # On a busy computer, the last orders may still wait for their cancellation.
    await service.cancel_expired_orders(stop)

    # Both must have happened, otherwise this test has not tested anything.
    assert {200, 409} == set(codes)
    for code, order in zip(codes, orders, strict=True):
        saved = await load_order(engine, order.id)
        if code == 409:
            await assert_cancelled(engine, order.id, TIMEOUT)
        elif send is reject:
            await assert_cancelled(
                engine, order.id, CancellationReason.RESTAURANT_REJECTED
            )
        else:
            assert saved.current_status is OrderStatus.ACCEPTED
            assert await load_refunds(engine, order.id) == []
        assert len(await load_history(engine, order.id)) == 1


# Checks several workers.
async def test_two_workers_share_the_overdue_orders(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Nobody cancels an order twice, and none is left over."""
    orders = await add_paid_orders(engine, 40, seconds_left=-1)

    # Plays one worker.
    async def work(name: str) -> None:
        """Cancel until nothing is overdue.

        Args:
            name: Name of the worker.
        """
        service = make_timeouts(engine, redis, settings, name)
        while await service.cancel_expired_orders(stop):
            pass

    await asyncio.gather(*(work(f"worker-{number}") for number in range(3)))
    # Somebody whose last round was empty may have left before the others were done.
    await work("last")

    for order in orders:
        await assert_cancelled(engine, order.id, TIMEOUT)
        assert await load_refund_events(engine, order.id) == ["REQUESTED"]
        assert len(await load_history(engine, order.id)) == 1


# --- Payments that arrive afterwards ---


# Checks a payment sender that repeats itself after everything is over.
async def test_payment_events_do_not_revive_a_cancelled_order(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """The order stays cancelled, there is one refund, and no new deadline."""
    order = await add_paid_order(
        engine, None, payment_status=PaymentStatus.PENDING, paid_at=None
    )
    event_id = f"payment_event_{uuid.uuid4().hex}"
    await send_payment(client, order.id, event_id)
    async with AsyncSession(engine) as session, session.begin():
        # As if two minutes had passed.
        await session.execute(
            update(Order)
            .where(Order.id == order.id)
            .values(
                paid_at=Order.paid_at - timedelta(seconds=121),
                acceptance_deadline=Order.acceptance_deadline - timedelta(seconds=121),
            )
        )
    await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)
    before = await assert_cancelled(engine, order.id, TIMEOUT)

    same = await send_payment(client, order.id, event_id)
    other = await send_payment(client, order.id)

    assert same.json() == {"status": "duplicate"}
    assert other.json() == {"status": "already_paid"}
    after = await assert_cancelled(engine, order.id, TIMEOUT)
    assert after.payment_status is PaymentStatus.REFUND_PENDING
    assert after.acceptance_deadline == before.acceptance_deadline
    assert await load_refund_events(engine, order.id) == ["REQUESTED"]


# --- What the customer sees ---


# Checks the live view of a customer who has the page open.
async def test_customer_follows_cancellation_and_refund(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The stream reports the cancellation, stays open, and ends with the refund."""
    order = await add_paid_order(engine, seconds_left=-1)
    async with (
        serve(settings) as server,
        follow(server, order.customer, order.id) as stream,
    ):
        first = await stream.next("snapshot")
        assert (first["status"], first["cancellation_reason"]) == ("PLACED", None)

        await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)
        cancelled = await stream.next("tracking_update")
        assert cancelled["status"] == "CANCELLED"
        assert cancelled["cancellation_reason"] == "RESTAURANT_ACCEPTANCE_TIMEOUT"
        # The customer still waits for something: the money.
        assert cancelled["payment_status"] == "REFUND_PENDING"
        await stream.expect_silence(0.2)

        service = make_refunds(engine, redis, settings, FakeProvider())
        await service.process_due_refunds(stop)
        last = await stream.next("completed")
        assert last["payment_status"] == "REFUNDED"
        await stream.expect_end()


# --- Failures ---


# Checks a crash in the middle.
async def test_crash_halfway_cancels_nothing(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the refund of one order cannot be saved, the whole batch is undone."""
    orders = await add_paid_orders(engine, 3, seconds_left=-1)
    real_add = RefundRepository.add
    count = 0

    # Works once and then fails.
    async def fail_later(self: RefundRepository, *values: object) -> None:
        """Save the first refund, and raise an error for the second one.

        Args:
            self: Repository that was called.
            *values: What it was called with.
        """
        nonlocal count
        count += 1
        if count == 2:
            raise ConnectionResetError
        await real_add(self, *values)

    service = make_timeouts(engine, redis, settings)
    with monkeypatch.context() as patch:
        patch.setattr(RefundRepository, "add", fail_later)
        with pytest.raises(ConnectionResetError):
            await service.cancel_expired_orders(stop)
    for order in orders:
        await assert_waiting(engine, order)

    await service.cancel_expired_orders(stop)
    for order in orders:
        await assert_cancelled(engine, order.id, TIMEOUT)


# Shortens the pauses of a complete worker.
@pytest.fixture
def quick(settings: Settings) -> Settings:
    """Return settings with which a worker looks twenty times per second.

    Args:
        settings: Settings of the test.
    """
    return settings.model_copy(
        update={
            "dispatch_scheduler_poll_interval_seconds": 0.05,
            "dispatch_stream_block_ms": 200,
        }
    )


# Lets a complete worker run in the background.
@pytest.fixture
async def worker(quick: Settings, stop: asyncio.Event) -> AsyncIterator[None]:
    """Run the dispatch worker, with all its loops, during a test.

    Args:
        quick: Settings of the worker.
        stop: Signal that ends it.
    """
    task = asyncio.create_task(run_worker(quick, stop))
    yield
    stop.set()
    await asyncio.wait_for(task, 10)


# Checks the whole way with a real deadline.
@pytest.mark.usefixtures("no_old_jobs", "worker")
async def test_worker_waits_for_the_real_deadline(engine: AsyncEngine) -> None:
    """The order is untouched until its deadline, and then cancelled and refunded."""
    order = await add_paid_order(engine, seconds_left=0.8)
    await asyncio.sleep(0.4)
    await assert_waiting(engine, order)

    # Tells whether the money is back.
    async def is_refunded() -> bool:
        """Look at the order."""
        saved = await load_order(engine, order.id)
        return saved.payment_status is PaymentStatus.REFUNDED

    await wait_until(is_refunded)

    saved = await assert_cancelled(engine, order.id, TIMEOUT)
    assert saved.cancelled_at is not None and saved.refunded_at is not None
    assert saved.acceptance_deadline is not None
    late = (saved.cancelled_at - saved.acceptance_deadline).total_seconds()
    assert 0 <= late < 1
    assert saved.cancelled_at <= saved.refunded_at
    assert await load_refund_events(engine, order.id) == ["REQUESTED", "SUCCEEDED"]


# Checks an outage of Redis.
@pytest.mark.usefixtures("no_old_jobs")
async def test_redis_is_not_needed(
    engine: AsyncEngine, quick: Settings, stop: asyncio.Event
) -> None:
    """Without Redis, orders are cancelled and money goes back all the same."""
    order = await add_paid_order(engine, seconds_left=-1)

    # Tells whether the money is back.
    async def is_refunded() -> bool:
        """Look at the order."""
        saved = await load_order(engine, order.id)
        return saved.payment_status is PaymentStatus.REFUNDED

    # Nobody listens on port 1, so every connection is refused.
    broken = quick.model_copy(update={"redis_url": through_proxy(quick.redis_url, 1)})
    task = asyncio.create_task(run_worker(broken, stop))
    try:
        await wait_until(is_refunded)
    finally:
        stop.set()
        await asyncio.wait_for(task, 15)
    await assert_cancelled(engine, order.id, TIMEOUT)


# Checks deadlines that pass while nobody is working.
@pytest.mark.usefixtures("no_old_jobs")
async def test_deadlines_survive_a_killed_worker(
    engine: AsyncEngine, settings: Settings
) -> None:
    """A worker is killed. Its successor finds the orders that became overdue since."""
    module = "app.workers.dispatch_worker"
    environment = {"DISPATCH_SCHEDULER_POLL_INTERVAL_SECONDS": "0.1"}
    first = await add_paid_order(engine, seconds_left=-1)

    # Waits until the money of an order is back.
    async def wait_for_refund(order: PaidOrder) -> None:
        """Look at an order until it is refunded.

        Args:
            order: Order to look at.
        """

        # Looks once.
        async def is_refunded() -> bool:
            """Return whether the order is refunded."""
            saved = await load_order(engine, order.id)
            return saved.payment_status is PaymentStatus.REFUNDED

        await wait_until(is_refunded)

    process = await start_worker_process(module, settings, **environment)
    try:
        await wait_for_refund(first)
    finally:
        process.send_signal(signal.SIGKILL)
        await process.communicate()
    second = await add_paid_order(engine, seconds_left=0.2)
    await asyncio.sleep(0.4)
    await assert_waiting(engine, second)

    process = await start_worker_process(module, settings, **environment)
    try:
        await wait_for_refund(second)
    finally:
        process.terminate()
        await process.communicate()
    await assert_cancelled(engine, second.id, TIMEOUT)
