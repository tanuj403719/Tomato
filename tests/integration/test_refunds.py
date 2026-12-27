"""Tests of giving money back exactly once, also when something breaks.

The payment system is a fake that can fail. Everything else is real: PostgreSQL, the
transactions, the claims and the worker.
"""

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.commands.retry_refunds import describe, parse_arguments, retry_refunds
from app.core.config import Settings
from app.models import Order, Refund, RefundEvent
from app.models.enums import (
    CancellationReason,
    OrderStatus,
    PaymentStatus,
    RefundEventType,
)
from app.repositories.refunds import RefundRepository
from app.services.cancellation import cancel_paid_order
from app.services.refunds import SimulatedRefundProvider
from tests.integration.database import violated_constraint
from tests.integration.dispatch import load_order
from tests.integration.refunds import (
    FakeProvider,
    add_paid_orders,
    load_refund_events,
    load_refunds,
    make_refund_due,
    make_refunds,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("no_old_refunds")]


# Prepares refunds that a worker has to handle.
async def add_refunds(engine: AsyncEngine, count: int = 1) -> list[uuid.UUID]:
    """Cancel paid orders like the application does. Return their IDs.

    Args:
        engine: Engine connected to the test database.
        count: How many orders.
    """
    paid = await add_paid_orders(engine, count)
    ids = [order.id for order in paid]
    async with AsyncSession(engine) as session, session.begin():
        for order in await session.scalars(select(Order).where(Order.id.in_(ids))):
            await cancel_paid_order(
                session, order, CancellationReason.RESTAURANT_ACCEPTANCE_TIMEOUT
            )
    return ids


# Reads which key the payment system gets.
async def load_key(engine: AsyncEngine, order_id: uuid.UUID) -> str:
    """Return the ID of the refund of an order, as text.

    Args:
        engine: Engine connected to the test database.
        order_id: The cancelled order.
    """
    [refund] = await load_refunds(engine, order_id)
    return str(refund.id)


# --- The normal way ---


# Checks a refund that works at once.
async def test_money_goes_back(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The full amount goes back, and only then the order says so."""
    [order_id] = await add_refunds(engine)
    before = await load_order(engine, order_id)
    provider = FakeProvider()
    service = make_refunds(engine, redis, settings, provider)

    assert await service.process_due_refunds(stop) is True
    # There is nothing left to do.
    assert await service.process_due_refunds(stop) is False

    key = await load_key(engine, order_id)
    order = await load_order(engine, order_id)
    [refund] = await load_refunds(engine, order_id)
    assert (before.payment_status, before.refunded_at) == (
        PaymentStatus.REFUND_PENDING,
        None,
    )
    assert provider.paid_back == {key: order.total_amount} == {key: Decimal("500.00")}
    assert order.payment_status is PaymentStatus.REFUNDED
    assert order.refunded_at == refund.refunded_at is not None
    assert refund.provider_reference == f"receipt_{key}"
    assert (refund.failure_count, refund.last_error, refund.claim_token) == (
        0,
        None,
        None,
    )
    # The refund changes nothing else: the order stays cancelled, and it was paid once.
    assert order.current_status is OrderStatus.CANCELLED
    assert order.paid_at == before.paid_at
    assert await load_refund_events(engine, order_id) == ["REQUESTED", "SUCCEEDED"]


# Checks the payment system of the demonstration.
async def test_simulated_provider_repeats_its_receipt() -> None:
    """The same key always gives the same receipt. No other system is contacted."""
    provider = SimulatedRefundProvider()

    first = await provider.refund("key-1", Decimal(5))

    assert first == await provider.refund("key-1", Decimal(5))
    assert first != await provider.refund("key-2", Decimal(5))


# --- Failures of the payment system ---


# Checks an outage that ends.
async def test_failed_attempts_are_repeated_with_growing_pauses(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Each attempt uses the same key, and the customer sees "pending" until the end."""
    [order_id] = await add_refunds(engine)
    provider = FakeProvider(failures=3)
    service = make_refunds(engine, redis, settings, provider)
    pauses = []

    for number in range(1, 4):
        assert await service.process_due_refunds(stop) is True
        # Not before the pause is over.
        assert await service.process_due_refunds(stop) is False
        order = await load_order(engine, order_id)
        assert order.payment_status is PaymentStatus.REFUND_PENDING
        [refund] = await load_refunds(engine, order_id)
        assert (refund.failure_count, refund.last_error) == (number, "ConnectionError")
        pauses.append(await make_refund_due(engine, order_id))
    await service.process_due_refunds(stop)

    # 2, 4 and 8 seconds, each shortened by up to a quarter by chance.
    assert pauses[0] < pauses[1] < pauses[2]
    assert 1 < pauses[0] <= 2
    assert 5 < pauses[2] <= 8
    key = await load_key(engine, order_id)
    assert provider.calls == [key] * 4
    assert provider.paid_back == {key: Decimal("500.00")}
    assert (await load_order(engine, order_id)).payment_status is PaymentStatus.REFUNDED
    assert await load_refund_events(engine, order_id) == [
        "REQUESTED",
        *["ATTEMPT_FAILED"] * 3,
        "SUCCEEDED",
    ]


# Checks a payment system that does not answer at all.
async def test_silence_counts_as_a_failure(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The worker waits only for a limited time. Then it plans another attempt."""
    [order_id] = await add_refunds(engine)

    # Never answers.
    class SilentProvider:
        """A payment system that accepts requests and says nothing."""

        # Waits for longer than anybody is patient.
        async def refund(self, idempotency_key: str, amount: Decimal) -> str:
            """Do not return within the time of a test.

            Args:
                idempotency_key: Names the refund.
                amount: How much to give back.
            """
            await asyncio.sleep(60)
            return idempotency_key

    hasty = settings.model_copy(update={"dispatch_operation_timeout_seconds": 0.3})
    await make_refunds(engine, redis, hasty, SilentProvider()).process_due_refunds(stop)

    [refund] = await load_refunds(engine, order_id)
    assert (refund.failure_count, refund.last_error) == (1, "TimeoutError")
    assert refund.refunded_at is None


# Checks that a broken refund does not hold up the others.
async def test_one_failure_does_not_stop_the_batch(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Of three refunds, the first one fails and the others are done."""
    ids = await add_refunds(engine, 3)
    provider = FakeProvider(failures=1)

    await make_refunds(engine, redis, settings, provider).process_due_refunds(stop)

    states = [(await load_order(engine, order_id)).payment_status for order_id in ids]
    assert states.count(PaymentStatus.REFUNDED) == 2
    assert states.count(PaymentStatus.REFUND_PENDING) == 1


# Checks a problem that does not go away.
async def test_giving_up_needs_a_person(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """After the last attempt, the refund waits for the command, which starts it again.

    The command shows the refund first. Only ``--apply`` changes something.
    """
    [order_id] = await add_refunds(engine)
    limited = settings.model_copy(update={"refund_max_attempts": 2})
    provider = FakeProvider(failures=2)
    service = make_refunds(engine, redis, limited, provider)
    for _ in range(2):
        await service.process_due_refunds(stop)
        await make_refund_due(engine, order_id)

    # No worker touches it any more, although its time has come.
    assert await service.process_due_refunds(stop) is False
    failed = await load_order(engine, order_id)
    [refund] = await load_refunds(engine, order_id)
    assert failed.payment_status is PaymentStatus.REFUND_FAILED
    assert failed.refunded_at is None
    assert refund.failed_at is not None

    shown = await retry_refunds(limited, 10, is_applied=False)
    assert [(item.order_id, item.is_restarted) for item in shown] == [
        (str(order_id), False)
    ]
    assert await service.process_due_refunds(stop) is False
    applied = await retry_refunds(limited, 10, is_applied=True)
    assert [(item.order_id, item.is_restarted) for item in applied] == [
        (str(order_id), True)
    ]
    pending = await load_order(engine, order_id)
    assert pending.payment_status is PaymentStatus.REFUND_PENDING
    # There is nothing left to start again.
    assert await retry_refunds(limited, 10, is_applied=True) == []

    assert await service.process_due_refunds(stop) is True
    assert (await load_order(engine, order_id)).payment_status is PaymentStatus.REFUNDED
    key = await load_key(engine, order_id)
    assert provider.calls == [key] * 3
    assert await load_refund_events(engine, order_id) == [
        "REQUESTED",
        "ATTEMPT_FAILED",
        "ATTEMPT_FAILED",
        "GAVE_UP",
        "RETRY_REQUESTED",
        "SUCCEEDED",
    ]


# Checks what the person at the keyboard sees.
def test_the_command_explains_itself() -> None:
    """Without options, it is harmless, and it says so."""
    options = parse_arguments([])
    assert (options.apply, options.limit) == (False, 100)
    assert parse_arguments(["--apply", "--limit", "5"]).limit == 5
    with pytest.raises(SystemExit):
        parse_arguments(["--limit", "0"])
    assert describe([], is_applied=False) == "No failed refunds."


# --- Exactly once ---


# Checks the most dangerous moment of all.
async def test_crash_after_the_payment_system_answered(
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The money is back, but nobody has written it down. It still goes back only once.

    The worker dies between the answer and the transaction. Its claim ends, the next
    worker asks again with the same key, and the payment system recognises it.
    """
    [order_id] = await add_refunds(engine)
    provider = FakeProvider()

    # Stands in for a power cut.
    async def die(*_: object) -> None:
        """End the round before anything is saved."""
        raise ConnectionResetError

    first = make_refunds(engine, redis, settings, provider, "first")
    with monkeypatch.context() as patch:
        patch.setattr(RefundRepository, "complete", die)
        with pytest.raises(ConnectionResetError):
            await first.process_due_refunds(stop)
    order = await load_order(engine, order_id)
    assert order.payment_status is PaymentStatus.REFUND_PENDING
    second = make_refunds(engine, redis, settings, provider, "second")
    # The claim of the dead worker is respected until it ends.
    assert await second.process_due_refunds(stop) is False
    seconds = await make_refund_due(engine, order_id)
    assert 0 < seconds <= settings.dispatch_claim_lease_seconds

    assert await second.process_due_refunds(stop) is True

    key = await load_key(engine, order_id)
    assert provider.calls == [key, key]
    assert provider.paid_back == {key: Decimal("500.00")}
    assert (await load_order(engine, order_id)).payment_status is PaymentStatus.REFUNDED
    assert await load_refund_events(engine, order_id) == ["REQUESTED", "SUCCEEDED"]


# Checks several workers.
async def test_workers_share_the_refunds(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Three workers, 40 refunds: each one is requested exactly once."""
    ids = await add_refunds(engine, 40)
    provider = FakeProvider()

    # Plays one worker.
    async def work(name: str) -> None:
        """Handle refunds until none is due.

        Args:
            name: Name of the worker.
        """
        service = make_refunds(engine, redis, settings, provider, name)
        while await service.process_due_refunds(stop):
            pass

    await asyncio.gather(*(work(f"worker-{number}") for number in range(3)))

    keys = [await load_key(engine, order_id) for order_id in ids]
    assert sorted(provider.calls) == sorted(keys)
    assert sum(provider.paid_back.values()) == 40 * Decimal("500.00")
    for order_id in ids:
        order = await load_order(engine, order_id)
        assert order.payment_status is PaymentStatus.REFUNDED
        assert await load_refund_events(engine, order_id) == ["REQUESTED", "SUCCEEDED"]


# Checks a worker that was too slow.
async def test_lost_claim_records_nothing(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """While one worker waits for its answer, another one takes the refund over.

    Both get the same receipt. Only the current owner of the claim writes it down.
    """
    [order_id] = await add_refunds(engine)
    fast = FakeProvider()

    # Answers after somebody else has done everything.
    class SlowProvider(FakeProvider):
        """A payment system whose answer comes too late."""

        # Lets the other worker finish first.
        async def refund(self, idempotency_key: str, amount: Decimal) -> str:
            """Return the receipt of the same payment system, but later.

            Args:
                idempotency_key: Names the refund.
                amount: How much to give back.
            """
            await make_refund_due(engine, order_id)
            other = make_refunds(engine, redis, settings, fast, "fast")
            assert await other.process_due_refunds(stop) is True
            return await fast.refund(idempotency_key, amount)

    await make_refunds(
        engine, redis, settings, SlowProvider(), "slow"
    ).process_due_refunds(stop)

    key = await load_key(engine, order_id)
    assert fast.paid_back == {key: Decimal("500.00")}
    assert await load_refund_events(engine, order_id) == ["REQUESTED", "SUCCEEDED"]


# Checks a worker that has to end.
async def test_stopping_gives_the_other_refunds_back(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The current refund is finished. The others are due again at once."""
    ids = await add_refunds(engine, 3)

    # Asks the worker to end during its first refund.
    class StoppingProvider(FakeProvider):
        """A payment system during a deployment."""

        # Handles the refund, and sets the signal.
        async def refund(self, idempotency_key: str, amount: Decimal) -> str:
            """Return a receipt and ask the worker to stop.

            Args:
                idempotency_key: Names the refund.
                amount: How much to give back.
            """
            stop.set()
            return await super().refund(idempotency_key, amount)

    provider = StoppingProvider()
    await make_refunds(engine, redis, settings, provider).process_due_refunds(stop)
    assert len(provider.calls) == 1

    # The successor does not have to wait for a claim to end.
    successor = FakeProvider()
    await make_refunds(engine, redis, settings, successor).process_due_refunds(
        asyncio.Event()
    )
    assert len(successor.calls) == 2
    for order_id in ids:
        order = await load_order(engine, order_id)
        assert order.payment_status is PaymentStatus.REFUNDED


# --- The last line of defence: rules of the database ---


# Checks that no program can write a second refund.
async def test_database_refuses_a_second_refund(engine: AsyncEngine) -> None:
    """One order, one refund, whatever a program tries."""
    [order_id] = await add_refunds(engine)
    async with AsyncSession(engine) as session:
        session.add(
            Refund(
                order_id=order_id,
                amount=Decimal("500.00"),
                reason=CancellationReason.RESTAURANT_REJECTED,
            )
        )
        with pytest.raises(IntegrityError) as error:
            await session.flush()
    assert violated_constraint(error.value) == "uq_refunds_order_id"


# Checks that no program can write a second success.
async def test_database_refuses_a_second_success(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """The history of a refund can contain only one successful payment."""
    [order_id] = await add_refunds(engine)
    provider = FakeProvider()
    await make_refunds(engine, redis, settings, provider).process_due_refunds(stop)
    [refund] = await load_refunds(engine, order_id)
    async with AsyncSession(engine) as session:
        session.add(
            RefundEvent(refund_id=refund.id, event_type=RefundEventType.SUCCEEDED)
        )
        with pytest.raises(IntegrityError) as error:
            await session.flush()
    assert violated_constraint(error.value) == "uq_refund_events_refund_id_succeeded"


# Checks states that must not exist.
@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"refunded_at": func.now()}, "ck_refunds_success_has_reference"),
        ({"provider_reference": "x"}, "ck_refunds_success_has_reference"),
        (
            {"claim_token": uuid.UUID(int=1), "failed_at": func.now()},
            "ck_refunds_one_state",
        ),
        ({"failure_count": -1}, "ck_refunds_failure_count_not_negative"),
        ({"amount": Decimal(-1)}, "ck_refunds_amount_range"),
    ],
)
async def test_database_refuses_impossible_refunds(
    engine: AsyncEngine, values: dict[str, object], constraint: str
) -> None:
    """A refund cannot be done without a receipt, or have two states at once."""
    [order_id] = await add_refunds(engine)
    async with AsyncSession(engine) as session:
        with pytest.raises(IntegrityError) as error:
            await session.execute(
                update(Refund).where(Refund.order_id == order_id).values(values)
            )
    assert violated_constraint(error.value) == constraint


# Checks orders whose columns contradict each other.
@pytest.mark.parametrize(
    ("is_cancelled", "values", "constraint"),
    [
        # Cancelled, but nobody owes the customer anything.
        (
            True,
            {"payment_status": PaymentStatus.SUCCEEDED},
            "ck_orders_cancelled_means_refund",
        ),
        # A refund for an order that goes on.
        (
            False,
            {"payment_status": PaymentStatus.REFUND_PENDING},
            "ck_orders_cancelled_means_refund",
        ),
        (
            True,
            {"payment_status": PaymentStatus.REFUNDED},
            "ck_orders_refunded_at_matches_payment_status",
        ),
        (
            False,
            {"cancellation_reason": CancellationReason.RESTAURANT_REJECTED},
            "ck_orders_cancellation_details_only_when_cancelled",
        ),
        (
            True,
            {"cancellation_reason": CancellationReason.RESTAURANT_REJECTED},
            "ck_orders_rejection_reason_when_rejected",
        ),
        (
            False,
            {"acceptance_deadline": func.now() - timedelta(days=1)},
            "ck_orders_acceptance_deadline_after_payment",
        ),
    ],
)
async def test_database_refuses_impossible_orders(
    engine: AsyncEngine,
    is_cancelled: bool,
    values: dict[str, object],
    constraint: str,
) -> None:
    """Money, status and reasons always fit together."""
    if is_cancelled:
        [order_id] = await add_refunds(engine)
    else:
        [paid] = await add_paid_orders(engine, 1)
        order_id = paid.id
    async with AsyncSession(engine) as session:
        with pytest.raises(IntegrityError) as error:
            await session.execute(
                update(Order).where(Order.id == order_id).values(values)
            )
    assert violated_constraint(error.value) == constraint
