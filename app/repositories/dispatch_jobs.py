"""Database operations on dispatch jobs.

A job is waiting, claimed or finished. ``available_at`` says when a waiting job is
due, or when the claim of a claimed job ends.

Lock order: order, then its job, then its offers, then a rider, and at the very end the
demo session if the order belongs to one. Everyone who needs
several of these locks must take them in this order, or two transactions could wait
for each other forever. ``claim`` and ``release`` lock only jobs.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DispatchJob, Order, OutboxEvent, RejectedMessage
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.models.outbox_event import ORDER_READY_FOR_DISPATCH
from app.schemas.dispatch import DispatchMessage

# READY orders for which nobody has started to look for a rider. There are only a
# few at any time, and an index finds the READY ones.
_WAITS_FOR_DISPATCH = (
    Order.current_status == OrderStatus.READY,
    Order.payment_status == PaymentStatus.SUCCEEDED,
    Order.dispatch_status == DispatchStatus.NOT_STARTED,
    Order.rider_id.is_(None),
    ~exists().where(DispatchJob.order_id == Order.id),
)


# Describes a job that a worker may work on.
@dataclass(frozen=True)
class ClaimedJob:
    """A copy of a job, usable after its transaction has ended.

    Attributes:
        id: ID of the job.
        order_id: Order that needs a rider.
        was_abandoned: Whether an earlier owner claimed it and never finished.
    """

    id: uuid.UUID
    order_id: uuid.UUID
    was_abandoned: bool


# Creates jobs, claims them and records their next step. The service commits.
class DispatchJobRepository:
    """Queries for dispatch jobs and rejected messages."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # --- Receiving messages ---

    # Finds out which order an event is really about.
    async def find_event_order(self, event_id: uuid.UUID) -> uuid.UUID | None:
        """Look up an event in the outbox, where it was created.

        Args:
            event_id: Event named by a message.

        Returns:
            Its order, or None if we never created such an event.
        """
        return await self._session.scalar(
            select(OutboxEvent.order_id).where(OutboxEvent.id == event_id)
        )

    # Checks whether the search was already started.
    async def job_exists(self, order_id: uuid.UUID) -> bool:
        """Look for the job of an order, finished or not.

        Args:
            order_id: Order that was locked before.

        Returns:
            Whether the order has a job.
        """
        job_id = await self._session.scalar(
            select(DispatchJob.id).where(DispatchJob.order_id == order_id)
        )
        return job_id is not None

    # Starts the search for a rider.
    async def add_job(self, order_id: uuid.UUID, event_id: uuid.UUID) -> uuid.UUID:
        """Create a job that is due at once.

        Args:
            order_id: Order that was locked before and has no job.
            event_id: Event that started the search.

        Returns:
            ID of the new job.
        """
        job = DispatchJob(id=uuid.uuid4(), order_id=order_id, event_id=event_id)
        self._session.add(job)
        await self._session.flush()
        return job.id

    # Remembers a message that cannot be used.
    async def reject_message(
        self, stream: str, entry_id: str, event_id: uuid.UUID | None, reason: str
    ) -> None:
        """Save which message was rejected and why. Repeating this is harmless.

        Args:
            stream: Key of the stream.
            entry_id: Entry ID chosen by Redis.
            event_id: Event named by the message, if readable.
            reason: Short reason without received values.
        """
        await self._session.execute(
            insert(RejectedMessage)
            .values(
                id=uuid.uuid4(),
                stream=stream,
                entry_id=entry_id,
                event_id=event_id,
                reason=reason,
            )
            .on_conflict_do_nothing(index_elements=["stream", "entry_id"])
        )

    # --- Finding forgotten orders ---

    # Finds orders whose message never arrived.
    async def find_lost_messages(
        self, grace: timedelta, limit: int
    ) -> list[DispatchMessage]:
        """Return messages that were published but have no result.

        Nothing is locked. An order may change at any moment after this, so whoever
        uses the result must check the order again under its lock.

        Args:
            grace: How old the publication must be.
            limit: Most messages to return.

        Returns:
            What the messages said, those published first at the front.
        """
        rows = await self._session.execute(
            select(
                OutboxEvent.id.label("event_id"),
                OutboxEvent.event_type,
                OutboxEvent.order_id,
                Order.restaurant_id,
                OutboxEvent.created_at,
            )
            .join(Order, Order.id == OutboxEvent.order_id)
            .where(
                *_WAITS_FOR_DISPATCH,
                OutboxEvent.event_type == ORDER_READY_FOR_DISPATCH,
                OutboxEvent.published_at <= func.now() - grace,
            )
            .order_by(OutboxEvent.published_at)
            .limit(limit)
        )
        return [DispatchMessage(**row._mapping) for row in rows]

    # Finds orders that nobody can repair automatically.
    async def find_orders_without_event(
        self, grace: timedelta, limit: int
    ) -> Sequence[uuid.UUID]:
        """Return forgotten orders whose event is missing or was rejected.

        Args:
            grace: How long nothing may have happened to the order.
            limit: Most orders to return.

        Returns:
            IDs of the orders, the oldest first.
        """
        usable_event = (
            exists()
            .where(OutboxEvent.order_id == Order.id)
            .where(OutboxEvent.event_type == ORDER_READY_FOR_DISPATCH)
            .where(OutboxEvent.rejected_at.is_(None))
        )
        result = await self._session.scalars(
            select(Order.id)
            .where(
                *_WAITS_FOR_DISPATCH,
                ~usable_event,
                Order.updated_at <= func.now() - grace,
            )
            .order_by(Order.updated_at)
            .limit(limit)
        )
        return result.all()

    # --- Working on jobs ---

    # Reads the clock that all workers share.
    async def current_time(self) -> datetime:
        """Return the time of PostgreSQL at this moment.

        ``now()`` would be the start of the transaction. If the transaction had
        to wait for a lock, that time is already in the past.
        """
        return await self._session.scalar(select(func.clock_timestamp()))

    # Reserves due jobs for one worker.
    async def claim(
        self, token: uuid.UUID, limit: int, lease: timedelta
    ) -> list[ClaimedJob]:
        """Claim the jobs that have been due for the longest time.

        This finds new jobs, expired offers, planned retries and jobs of crashed
        workers alike: in each case, ``available_at`` has passed.

        Args:
            token: New random ID of this claim.
            limit: Most jobs to claim.
            lease: How long they are reserved.

        Returns:
            The claimed jobs. Empty if nothing is due.
        """
        rows = (
            await self._session.execute(
                select(
                    DispatchJob.id,
                    DispatchJob.order_id,
                    DispatchJob.claim_token.is_not(None).label("was_abandoned"),
                )
                .where(
                    DispatchJob.finished_at.is_(None),
                    DispatchJob.available_at <= func.now(),
                )
                .order_by(DispatchJob.available_at)
                .limit(limit)
                # Pass over jobs that another worker is claiming right now.
                .with_for_update(skip_locked=True)
            )
        ).all()
        if rows:
            await self._session.execute(
                update(DispatchJob)
                .where(DispatchJob.id.in_([row.id for row in rows]))
                .values(claim_token=token, available_at=func.now() + lease)
            )
        return [ClaimedJob(**row._mapping) for row in rows]

    # Loads a job for its owner.
    async def lock_claimed_job(
        self, job_id: uuid.UUID, token: uuid.UUID
    ) -> DispatchJob | None:
        """Lock a job if the claim is still the current one.

        Lock its order before calling this.

        Args:
            job_id: Job to lock until the transaction ends.
            token: Token it was claimed with.

        Returns:
            The job, or None if another worker has claimed it since.
        """
        return await self._session.scalar(
            select(DispatchJob)
            .where(DispatchJob.id == job_id, DispatchJob.claim_token == token)
            .with_for_update()
        )

    # Loads the job of an order, whoever is working on it.
    async def lock_order_job(self, order_id: uuid.UUID) -> DispatchJob | None:
        """Lock the job of an order for a rider who accepts.

        A worker may own the job at this moment. That does not matter: finishing
        the job removes its claim, and the worker notices this before it changes
        anything.

        Args:
            order_id: Order that was locked before.

        Returns:
            The job, or None if the order has none.
        """
        return await self._session.scalar(
            select(DispatchJob)
            .where(DispatchJob.order_id == order_id)
            .with_for_update()
        )

    # Decides when a job is looked at again.
    async def schedule(self, job: DispatchJob, due_at: datetime) -> None:
        """End the claim and plan the next step.

        Args:
            job: Job that was locked by its owner.
            due_at: Time of the next step.
        """
        job.claim_token = None
        job.available_at = due_at
        job.failure_count = 0
        job.last_error = None
        await self._session.flush()

    # Plans another attempt after a technical problem.
    async def record_failure(
        self, job: DispatchJob, due_at: datetime, error: str
    ) -> None:
        """End the claim, count the failure and plan the next attempt.

        Args:
            job: Job that was locked by its owner.
            due_at: Time of the next attempt.
            error: Short reason without private data.
        """
        job.claim_token = None
        job.available_at = due_at
        job.failure_count += 1
        job.last_error = error
        await self._session.flush()

    # Ends the search.
    async def finish(self, job: DispatchJob, reason: str | None = None) -> None:
        """Mark a job as finished, so that nobody looks at it again.

        Args:
            job: Job that was locked by its owner, or by ``lock_order_job``.
            reason: Why it ended without a rider, if that is worth knowing.
        """
        if reason is not None:
            job.last_error = reason
        job.claim_token = None
        job.finished_at = func.now()
        await self._session.flush()

    # Gives back jobs that were claimed but not started.
    async def release(self, job_ids: Sequence[uuid.UUID], token: uuid.UUID) -> None:
        """Make jobs due again at once.

        Args:
            job_ids: Jobs to give back.
            token: Token they were claimed with. Jobs that have a new owner are
                left alone.
        """
        await self._session.execute(
            update(DispatchJob)
            .where(DispatchJob.id.in_(job_ids), DispatchJob.claim_token == token)
            .values(claim_token=None, available_at=func.now())
        )
