"""Database operations that remove the records of old demonstrations.

Lock order: orders first, as everywhere else. See ``dispatch_jobs.py``. Whoever works on
an order at the same moment is therefore waited for, and never the other way round.
"""

import uuid
from collections.abc import Collection, Sequence
from datetime import timedelta

from sqlalchemy import ColumnElement, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.models.enums import OrderStatus

# Records that belong to an order.
_ORDER_RECORDS = (
    DispatchJob,
    OutboxEvent,
    RiderOffer,
    OrderStatusHistory,
    PaymentEvent,
    Refund,
)
# Everything that belongs to a demonstration. Whatever points to another record comes
# before it: PostgreSQL refuses to delete a record while something points to it. That is
# also our protection. A record that we have forgotten here cannot lose its order.
_ALL_RECORDS = (
    # Points to a refund and not to an order, so it comes first.
    RefundEvent,
    *_ORDER_RECORDS,
    Order,
    Customer,
    Restaurant,
    Rider,
    DemoSessionRecord,
)

# The work of the background workers that is not done yet.
_HAS_OPEN_WORK = or_(
    exists().where(
        Order.demo_session_id == DemoSessionRecord.id,
        OutboxEvent.order_id == Order.id,
        OutboxEvent.published_at.is_(None),
        OutboxEvent.rejected_at.is_(None),
    ),
    exists().where(
        Order.demo_session_id == DemoSessionRecord.id,
        DispatchJob.order_id == Order.id,
        DispatchJob.finished_at.is_(None),
    ),
    # A paid order that nobody has accepted will be cancelled in a moment.
    exists().where(
        Order.demo_session_id == DemoSessionRecord.id,
        Order.current_status == OrderStatus.PLACED,
        Order.acceptance_deadline.is_not(None),
    ),
    # Somebody still has to get money back. That includes refunds that wait for a
    # person: their records are the only proof.
    exists().where(
        Order.demo_session_id == DemoSessionRecord.id,
        Refund.order_id == Order.id,
        Refund.refunded_at.is_(None),
    ),
)


# Decides which sessions are old.
def _ended_before(retention: timedelta) -> ColumnElement[bool]:
    """Compare the end of a session with the clock of PostgreSQL.

    A session ends when the visitor ends it, or at the latest when it expires. LEAST
    ignores an empty ``ended_at``.

    Args:
        retention: How long the records are kept after the end.
    """
    end = func.least(DemoSessionRecord.ended_at, DemoSessionRecord.expires_at)
    return end < func.now() - retention


# Chooses the records of some sessions.
def _belongs_to(model: type, session_ids: Collection[uuid.UUID]) -> ColumnElement[bool]:
    """Return the condition for the records of a table.

    Ordinary records have no session, so none of these conditions can ever be true for
    them.

    Args:
        model: Table to look at.
        session_ids: Sessions whose records are meant.
    """
    order_ids = select(Order.id).where(Order.demo_session_id.in_(session_ids))
    if model in _ORDER_RECORDS:
        return model.order_id.in_(order_ids)
    if model is RefundEvent:
        return RefundEvent.refund_id.in_(
            select(Refund.id).where(Refund.order_id.in_(order_ids))
        )
    if model is DemoSessionRecord:
        return DemoSessionRecord.id.in_(session_ids)
    return model.demo_session_id.in_(session_ids)


# Finds and deletes old demonstrations. It never commits: the service does.
class DemoCleanupRepository:
    """Queries over all records of a demonstration."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Finds what may be deleted.
    async def find_removable(
        self, retention: timedelta, limit: int
    ) -> Sequence[uuid.UUID]:
        """Return sessions that ended long ago and have no open work.

        Args:
            retention: How long the records are kept after the end.
            limit: Most sessions to return.

        Returns:
            IDs of the sessions, the oldest first.
        """
        result = await self._session.scalars(
            select(DemoSessionRecord.id)
            .where(_ended_before(retention), ~_HAS_OPEN_WORK)
            .order_by(DemoSessionRecord.expires_at, DemoSessionRecord.id)
            .limit(limit)
        )
        return result.all()

    # Counts what has to wait.
    async def count_waiting(self, retention: timedelta) -> int:
        """Return how many old sessions still have open work.

        The workers finish the work of an ended session quickly. So a number above zero
        means that a worker does not run.

        Args:
            retention: How long the records are kept after the end.
        """
        return await self._session.scalar(
            select(func.count())
            .select_from(DemoSessionRecord)
            .where(_ended_before(retention), _HAS_OPEN_WORK)
        )

    # Checks one session again, now that nobody else can change it.
    async def lock_if_removable(
        self, session_id: uuid.UUID, retention: timedelta
    ) -> bool:
        """Lock the orders of a session and repeat the check of ``find_removable``.

        Args:
            session_id: Session to delete.
            retention: How long the records are kept after the end.

        Returns:
            Whether it may still be deleted. False also if another cleanup was faster.
        """
        await self._session.execute(
            select(Order.id)
            .where(Order.demo_session_id == session_id)
            # The same sequence for everybody, so two cleanups never wait for each
            # other.
            .order_by(Order.id)
            .with_for_update()
        )
        found = await self._session.scalar(
            select(DemoSessionRecord.id).where(
                DemoSessionRecord.id == session_id,
                _ended_before(retention),
                ~_HAS_OPEN_WORK,
            )
        )
        return found is not None

    # Shows what a deletion would do.
    async def count_records(self, session_ids: Collection[uuid.UUID]) -> dict[str, int]:
        """Count the records of some sessions, without changing anything.

        Args:
            session_ids: Sessions to look at.

        Returns:
            Name of each table and the number of its records.
        """
        return {
            model.__tablename__: await self._session.scalar(
                select(func.count())
                .select_from(model)
                .where(_belongs_to(model, session_ids))
            )
            for model in _ALL_RECORDS
        }

    # Deletes one session.
    async def delete(self, session_id: uuid.UUID) -> dict[str, int]:
        """Delete everything that belongs to a session.

        Args:
            session_id: Session that was locked by ``lock_if_removable``.

        Returns:
            Name of each table and the number of deleted records.

        Raises:
            sqlalchemy.exc.IntegrityError: If a record of somebody else points to one of
                them. Then nothing is deleted.
        """
        counts = {}
        for model in _ALL_RECORDS:
            result = await self._session.execute(
                delete(model).where(_belongs_to(model, {session_id}))
            )
            counts[model.__tablename__] = result.rowcount
        return counts
