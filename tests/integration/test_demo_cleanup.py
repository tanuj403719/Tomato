"""Tests of the removal of old demonstrations, always in a temporary database."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.commands.clean_demos import clean_demos, describe, parse_arguments
from app.core.config import Settings
from app.db.postgres import create_session_factory
from app.models import (
    Customer,
    DemoSessionRecord,
    DispatchJob,
    Order,
    OrderStatusHistory,
    OutboxEvent,
    PaymentEvent,
    Refund,
    RefundEvent,
    Restaurant,
    Rider,
    RiderOffer,
)
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    RefundEventType,
)
from app.repositories.orders import OrderRepository
from app.services.demo_cleanup import CleanupResult, DemoCleanupService
from tests.integration.database import wait_until_blocked
from tests.integration.factories import (
    cancelled_and_refunded,
    make_assigned_order,
    make_customer,
    make_ready_order,
    make_restaurant,
    make_rider,
)

pytestmark = pytest.mark.integration

RETENTION = timedelta(days=7)
# What belongs to one demonstration of ``add_demo``.
RECORDS = {
    "demo_sessions": 1,
    "customers": 1,
    "restaurants": 1,
    "riders": 3,
    "orders": 3,
    "outbox_events": 1,
    "dispatch_jobs": 1,
    "rider_offers": 3,
    "order_status_history": 3,
    "payment_events": 1,
    "refunds": 1,
    "refund_events": 2,
}
MODELS = (
    Customer,
    DemoSessionRecord,
    DispatchJob,
    Order,
    OrderStatusHistory,
    OutboxEvent,
    PaymentEvent,
    Refund,
    RefundEvent,
    Restaurant,
    Rider,
    RiderOffer,
)


# Removes what other tests have left, so that only the own sessions are old.
@pytest.fixture(autouse=True)
async def no_old_demos(engine: AsyncEngine) -> None:
    """Make every session of earlier tests a recent one.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DemoSessionRecord).values(expires_at=func.now(), ended_at=None)
        )


# Saves a demonstration with a delivered, an unpaid and a cancelled order.
async def add_demo(
    engine: AsyncEngine, days_ago: float | None, *, is_finished: bool = True
) -> uuid.UUID:
    """Create one record of every kind that a demonstration can have.

    Args:
        engine: Engine connected to the test database.
        days_ago: When the visitor ended the session. None if it is still running.
        is_finished: Whether the background workers have done all their work.

    Returns:
        ID of the session.
    """
    now = datetime.now(UTC)
    ended_at = None if days_ago is None else now - timedelta(days=days_ago)
    demo = DemoSessionRecord(
        id=uuid.uuid4(),
        # It would have lasted for one more hour.
        expires_at=(ended_at or now) + timedelta(hours=1),
        ended_at=ended_at,
    )
    scope = {"demo_session_id": demo.id}
    customer = make_customer(**scope)
    restaurant = make_restaurant(**scope)
    riders = [make_rider(**scope) for _ in range(3)]
    shared = scope | {"customer": customer, "restaurant": restaurant}
    delivered = make_assigned_order(
        **shared,
        rider=riders[0],
        current_status=OrderStatus.DELIVERED,
        dispatch_status=DispatchStatus.COMPLETED,
    )
    unpaid = make_ready_order(
        **shared,
        current_status=OrderStatus.PLACED,
        payment_status=PaymentStatus.PENDING,
        paid_at=None,
    )
    cancelled = make_ready_order(**shared, **cancelled_and_refunded())
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(demo)
        await session.flush()
        session.add_all([customer, restaurant, *riders])
        session.add_all([delivered, unpaid, cancelled])
        await session.flush()
        event = OutboxEvent(
            id=uuid.uuid4(),
            order_id=delivered.id,
            event_type="ORDER_READY_FOR_DISPATCH",
            payload={},
            published_at=now,
        )
        refund = Refund(
            order_id=cancelled.id,
            amount=Decimal("500.00"),
            reason=CancellationReason.RESTAURANT_ACCEPTANCE_TIMEOUT,
            provider_reference="simulated-refund",
            refunded_at=cancelled.refunded_at,
        )
        session.add_all([event, refund])
        await session.flush()
        session.add_all(
            [
                DispatchJob(
                    order_id=delivered.id,
                    event_id=event.id,
                    finished_at=now if is_finished else None,
                ),
                PaymentEvent(
                    order_id=delivered.id,
                    external_event_id=str(uuid.uuid4()),
                    event_type="payment.succeeded",
                    amount=Decimal("500.00"),
                    request_fingerprint="b" * 64,
                ),
                *(
                    OrderStatusHistory(order_id=order.id, new_status=OrderStatus.PLACED)
                    for order in (delivered, unpaid, cancelled)
                ),
                *(
                    RefundEvent(refund_id=refund.id, event_type=event_type)
                    for event_type in (
                        RefundEventType.REQUESTED,
                        RefundEventType.SUCCEEDED,
                    )
                ),
                *(
                    RiderOffer(
                        order_id=delivered.id,
                        rider_id=rider.id,
                        status=OfferStatus.EXPIRED,
                        expires_at=now + timedelta(seconds=30),
                    )
                    for rider in riders
                ),
            ]
        )
        await session.commit()
    return demo.id


# Counts everything.
async def count_everything(engine: AsyncEngine) -> dict[str, int]:
    """Return the number of rows of each table.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session:
        return {
            model.__tablename__: await session.scalar(
                select(func.count()).select_from(model)
            )
            for model in MODELS
        }


# Compares two counts.
def difference(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    """Return how many rows each table has lost.

    Args:
        before: Earlier counts.
        after: Later counts.
    """
    return {table: before[table] - after[table] for table in before}


# Checks whether a demonstration still exists.
async def demo_exists(engine: AsyncEngine, demo_id: uuid.UUID) -> bool:
    """Return whether the record of a session exists.

    Args:
        engine: Engine connected to the test database.
        demo_id: Session to look for.
    """
    async with AsyncSession(engine) as session:
        return await session.get(DemoSessionRecord, demo_id) is not None


# Builds the service.
def make_service(engine: AsyncEngine) -> DemoCleanupService:
    """Return a cleanup that keeps everything for seven days.

    Args:
        engine: Engine connected to the test database.
    """
    return DemoCleanupService(create_session_factory(engine), RETENTION)


# --- What is deleted, and what is not ---


# Checks the harmless mode.
async def test_preview_only_counts(engine: AsyncEngine) -> None:
    """It names exactly what a run would delete, and changes nothing."""
    await add_demo(engine, days_ago=8)
    before = await count_everything(engine)

    result = await make_service(engine).preview(limit=10)

    assert result == CleanupResult(RECORDS, waiting=0)
    assert await count_everything(engine) == before


# Checks the real mode.
async def test_an_old_demo_disappears_completely(engine: AsyncEngine) -> None:
    """Every record of the session is deleted, and no other one."""
    recent = await add_demo(engine, days_ago=6.9)
    running = await add_demo(engine, days_ago=None)
    old = await add_demo(engine, days_ago=7.1)
    # Ordinary orders have no session, however old they are.
    async with AsyncSession(engine) as session, session.begin():
        session.add(
            make_assigned_order(created_at=datetime.now(UTC) - timedelta(days=99))
        )
    before = await count_everything(engine)

    result = await make_service(engine).run(limit=10)

    assert result == CleanupResult(RECORDS, waiting=0)
    assert difference(before, await count_everything(engine)) == RECORDS
    assert not await demo_exists(engine, old)
    assert await demo_exists(engine, recent)
    assert await demo_exists(engine, running)
    # There is nothing left to do.
    assert (await make_service(engine).run(limit=10)).records == {}


# Checks a session that nobody has ended.
async def test_an_expired_demo_counts_from_its_expiry(engine: AsyncEngine) -> None:
    """A visitor who just closes the browser leaves a session that expires."""
    demo_id = await add_demo(engine, days_ago=8)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DemoSessionRecord)
            .where(DemoSessionRecord.id == demo_id)
            .values(ended_at=None)
        )

    assert (await make_service(engine).run(limit=10)).records == RECORDS


# Checks work that nobody has done yet.
@pytest.mark.parametrize("open_work", ["job", "event", "refund", "deadline"])
async def test_open_work_is_never_deleted(engine: AsyncEngine, open_work: str) -> None:
    """If a worker has not finished, the session stays, and the result says so."""
    demo_id = await add_demo(engine, days_ago=30, is_finished=open_work != "job")
    of_this_demo = select(Order.id).where(Order.demo_session_id == demo_id)
    changes = {
        "event": update(OutboxEvent)
        .where(OutboxEvent.order_id.in_(of_this_demo))
        .values(published_at=None),
        # The customer does not have the money yet.
        "refund": update(Refund)
        .where(Refund.order_id.in_(of_this_demo))
        .values(refunded_at=None, provider_reference=None),
        # Paid, and the restaurant has not answered: this order will be cancelled.
        "deadline": update(Order)
        .where(Order.id.in_(of_this_demo), Order.payment_status == "PENDING")
        .values(
            payment_status=PaymentStatus.SUCCEEDED,
            paid_at=func.now(),
            acceptance_deadline=func.now() + timedelta(minutes=2),
        ),
    }
    if open_work in changes:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(changes[open_work])

    try:
        preview = await make_service(engine).preview(limit=10)
        result = await make_service(engine).run(limit=10)
    finally:
        await finish_everything(engine)

    assert preview.records["demo_sessions"] == 0
    assert preview.waiting == 1
    assert result == CleanupResult({}, waiting=1)
    assert await demo_exists(engine, demo_id)


# Leaves nothing for the workers of other tests.
async def finish_everything(engine: AsyncEngine) -> None:
    """Finish all jobs, events and refunds, and forget all deadlines.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.finished_at.is_(None))
            .values(finished_at=func.now())
        )
        await session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .values(published_at=func.now())
        )
        await session.execute(
            update(Refund)
            .where(Refund.refunded_at.is_(None))
            .values(refunded_at=func.now(), provider_reference="finished by a test")
        )
        await session.execute(update(Order).values(acceptance_deadline=None))


# Checks the protection by the foreign keys.
async def test_records_of_others_stop_the_deletion(engine: AsyncEngine) -> None:
    """If somebody else's order points to a demo rider, that session stays complete."""
    entangled = await add_demo(engine, days_ago=9)
    healthy = await add_demo(engine, days_ago=8)
    async with AsyncSession(engine) as session, session.begin():
        rider_id = await session.scalar(
            select(Rider.id).where(Rider.demo_session_id == entangled).limit(1)
        )
        rider = await session.get_one(Rider, rider_id)
        session.add(make_assigned_order(rider=rider))
    before = await count_everything(engine)

    result = await make_service(engine).run(limit=10)

    assert result == CleanupResult(RECORDS, waiting=0, refused=[entangled])
    assert difference(before, await count_everything(engine)) == RECORDS
    assert await demo_exists(engine, entangled)
    assert not await demo_exists(engine, healthy)


# Checks that one run stays small.
async def test_the_oldest_demos_are_deleted_first(engine: AsyncEngine) -> None:
    """A run handles at most as many sessions as allowed."""
    younger = await add_demo(engine, days_ago=8)
    older = await add_demo(engine, days_ago=9)

    await make_service(engine).run(limit=1)

    assert not await demo_exists(engine, older)
    assert await demo_exists(engine, younger)


# --- At the same time as others ---


# Checks two people, or a person and a timer.
async def test_two_cleanups_do_not_disturb_each_other(engine: AsyncEngine) -> None:
    """Each session is deleted and counted exactly once."""
    for _ in range(4):
        await add_demo(engine, days_ago=8)

    results = await asyncio.gather(*(make_service(engine).run(10) for _ in range(3)))

    total: dict[str, int] = dict.fromkeys(RECORDS, 0)
    for result in results:
        assert result.refused == []
        for table, count in result.records.items():
            total[table] += count
    assert total == {table: 4 * count for table, count in RECORDS.items()}


# Checks work that begins at the very last moment.
async def test_work_that_appears_meanwhile_is_noticed(engine: AsyncEngine) -> None:
    """The cleanup waits for a transaction on an order, and then looks again."""
    demo_id = await add_demo(engine, days_ago=8)
    async with AsyncSession(engine) as worker:
        order_id = await worker.scalar(
            select(DispatchJob.order_id)
            .join(Order, Order.id == DispatchJob.order_id)
            .where(Order.demo_session_id == demo_id)
        )
        await OrderRepository(worker).lock_order(order_id)
        cleanup = asyncio.create_task(make_service(engine).run(limit=10))
        await wait_until_blocked(engine)
        # As if a worker had started again after a very long break.
        await worker.execute(
            update(DispatchJob)
            .where(DispatchJob.order_id == order_id)
            .values(finished_at=None)
        )
        await worker.commit()
    result = await cleanup

    try:
        assert result == CleanupResult({}, waiting=1)
        assert await demo_exists(engine, demo_id)
    finally:
        await finish_everything(engine)


# --- The command ---


# Checks the program that a person starts.
async def test_command_uses_the_retention_from_the_settings(
    engine: AsyncEngine, settings: Settings
) -> None:
    """Without --apply, it changes nothing."""
    demo_id = await add_demo(engine, days_ago=3)
    short = settings.model_copy(update={"demo_retention_days": 2})

    kept = await clean_demos(settings, 10, is_applied=True)
    preview = await clean_demos(short, 10, is_applied=False)
    assert await demo_exists(engine, demo_id)
    deleted = await clean_demos(short, 10, is_applied=True)

    assert kept.records == {}
    assert preview.records == deleted.records == RECORDS
    assert not await demo_exists(engine, demo_id)


# Checks what the person reads.
@pytest.mark.parametrize(
    ("result", "is_applied", "expected"),
    [
        (CleanupResult({}, 0), True, ["Deleted: 0 demo sessions"]),
        (
            CleanupResult(RECORDS, 0),
            False,
            ["Would delete: 1 demo sessions", "orders: 3", "Nothing was changed"],
        ),
        (CleanupResult(RECORDS, 3), True, ["Deleted: 1", "Kept: 3 old sessions"]),
        (
            CleanupResult({}, 0, [uuid.UUID(int=7)]),
            True,
            ["Kept: 1 sessions to which other records point", str(uuid.UUID(int=7))],
        ),
    ],
)
def test_the_result_is_explained(
    result: CleanupResult, is_applied: bool, expected: list[str]
) -> None:
    """Every number has a meaning, and nothing is hidden."""
    description = describe(result, is_applied=is_applied)

    for part in expected:
        assert part in description


# Checks the options.
def test_deleting_must_be_asked_for() -> None:
    """The default is harmless, and a run is always limited."""
    options: Any = parse_arguments([])
    assert (options.apply, options.limit) == (False, 200)
    assert parse_arguments(["--apply", "--limit", "5"]).limit == 5
    with pytest.raises(SystemExit):
        parse_arguments(["--limit", "0"])
