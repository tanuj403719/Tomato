"""Database operations on refunds.

A refund is waiting, claimed, done or given up. ``available_at`` says when a waiting one
is due, or when the claim of a claimed one ends. It works like ``dispatch_jobs.py``.

Lock order: the order first, then its refund. ``claim`` and ``release`` lock only
refunds, and never wait for anybody.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order, Refund, RefundEvent
from app.models.enums import CancellationReason, PaymentStatus, RefundEventType


# Describes a refund that a worker may work on.
@dataclass(frozen=True)
class ClaimedRefund:
    """A copy of a refund, usable after its transaction has ended.

    Attributes:
        id: ID of the refund, which is also the key for the payment system.
        order_id: The cancelled order.
        amount: What the customer paid.
        was_abandoned: Whether an earlier owner claimed it and never finished.
    """

    id: uuid.UUID
    order_id: uuid.UUID
    amount: Decimal
    was_abandoned: bool


# Creates refunds, claims them and records their results. The service commits.
class RefundRepository:
    """Queries for refunds and their history."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Writes down that money must go back.
    async def add(self, order: Order, reason: CancellationReason) -> None:
        """Create the refund of an order. It is due at once.

        Args:
            order: Order that was locked and cancelled in this transaction.
            reason: Why it was cancelled.

        Raises:
            sqlalchemy.exc.IntegrityError: If the order already has a refund. The lock
                on the order prevents this. If the lock ever failed, the unique
                constraint would still undo the second cancellation completely.
        """
        refund = Refund(
            id=uuid.uuid4(),
            order_id=order.id,
            amount=order.total_amount,
            reason=reason,
        )
        self._session.add(refund)
        await self._session.flush()
        await self._add_event(refund, RefundEventType.REQUESTED, reason.value)

    # Reserves due refunds for one worker.
    async def claim(
        self, token: uuid.UUID, limit: int, lease: timedelta
    ) -> list[ClaimedRefund]:
        """Claim the refunds that have been due for the longest time.

        This finds new refunds, planned retries and refunds of crashed workers alike: in
        each case, ``available_at`` has passed.

        Args:
            token: New random ID of this claim.
            limit: Most refunds to claim.
            lease: How long they are reserved.

        Returns:
            The claimed refunds. Empty if nothing is due.
        """
        rows = (
            await self._session.execute(
                select(
                    Refund.id,
                    Refund.order_id,
                    Refund.amount,
                    Refund.claim_token.is_not(None).label("was_abandoned"),
                )
                .where(
                    # The first two conditions are those of the partial index.
                    Refund.refunded_at.is_(None),
                    Refund.failed_at.is_(None),
                    Refund.available_at <= func.now(),
                )
                .order_by(Refund.available_at)
                .limit(limit)
                # Pass over refunds that another worker is claiming right now.
                .with_for_update(skip_locked=True)
            )
        ).all()
        if rows:
            await self._session.execute(
                update(Refund)
                .where(Refund.id.in_([row.id for row in rows]))
                .values(claim_token=token, available_at=func.now() + lease)
            )
        return [ClaimedRefund(**row._mapping) for row in rows]

    # Gives back refunds that were claimed but not started.
    async def release(self, refund_ids: Sequence[uuid.UUID], token: uuid.UUID) -> None:
        """Make refunds due again at once.

        Args:
            refund_ids: Refunds to give back.
            token: Token they were claimed with. Refunds that have a new owner are left
                alone.
        """
        await self._session.execute(
            update(Refund)
            .where(Refund.id.in_(refund_ids), Refund.claim_token == token)
            .values(claim_token=None, available_at=func.now())
        )

    # Loads a refund for its owner.
    async def lock_claimed(
        self, refund_id: uuid.UUID, token: uuid.UUID
    ) -> Refund | None:
        """Lock a refund if the claim is still the current one.

        Lock its order before calling this.

        Args:
            refund_id: Refund to lock until the transaction ends.
            token: Token it was claimed with.

        Returns:
            The refund, or None if somebody else has claimed or finished it since.
        """
        return await self._session.scalar(
            select(Refund)
            .where(Refund.id == refund_id, Refund.claim_token == token)
            .with_for_update()
        )

    # Records that the customer has the money.
    async def complete(self, order: Order, refund: Refund, reference: str) -> None:
        """Mark a refund and its order as refunded.

        Args:
            order: Order that was locked first.
            refund: Refund that was locked by its owner.
            reference: Receipt of the payment system.
        """
        refund.claim_token = None
        refund.last_error = None
        refund.provider_reference = reference
        refund.refunded_at = func.now()
        order.payment_status = PaymentStatus.REFUNDED
        order.refunded_at = func.now()
        await self._add_event(refund, RefundEventType.SUCCEEDED, reference)

    # Plans another attempt.
    async def record_failure(
        self, refund: Refund, delay: timedelta, error: str
    ) -> None:
        """End the claim, count the failure and plan the next attempt.

        Args:
            refund: Refund that was locked by its owner.
            delay: Time until the next attempt.
            error: Short reason without private data.
        """
        refund.claim_token = None
        refund.failure_count += 1
        refund.last_error = error
        refund.available_at = func.clock_timestamp() + delay
        await self._add_event(refund, RefundEventType.ATTEMPT_FAILED, error)

    # Stops trying.
    async def give_up(self, order: Order, refund: Refund, error: str) -> None:
        """Record the last failure, and that a person has to help.

        Args:
            order: Order that was locked first.
            refund: Refund that was locked by its owner.
            error: Short reason without private data.
        """
        await self.record_failure(refund, timedelta(0), error)
        refund.failed_at = func.now()
        order.payment_status = PaymentStatus.REFUND_FAILED
        await self._add_event(refund, RefundEventType.GAVE_UP, error)

    # Finds refunds that need a person.
    async def find_failed(self, limit: int) -> Sequence[Refund]:
        """Return refunds whose automatic attempts have all failed.

        Args:
            limit: Most refunds to return.

        Returns:
            The refunds, the oldest failure first.
        """
        result = await self._session.scalars(
            select(Refund)
            .where(Refund.failed_at.is_not(None))
            .order_by(Refund.failed_at, Refund.id)
            .limit(limit)
        )
        return result.all()

    # Starts the attempts again.
    async def restart(self, order: Order, refund_id: uuid.UUID) -> bool:
        """Make a failed refund due again, with a new series of attempts.

        It keeps its ID, and therefore its key for the payment system. If one of the old
        attempts did work after all, the system recognises the key.

        Args:
            order: Its order, which was locked first.
            refund_id: Refund to start again.

        Returns:
            False if it is not failed any more, for example because somebody else has
            just started it again.
        """
        refund = await self._session.scalar(
            select(Refund)
            .where(Refund.id == refund_id, Refund.failed_at.is_not(None))
            .with_for_update()
        )
        if refund is None:
            return False
        refund.failed_at = None
        refund.failure_count = 0
        refund.available_at = func.now()
        order.payment_status = PaymentStatus.REFUND_PENDING
        await self._add_event(refund, RefundEventType.RETRY_REQUESTED)
        return True

    # Adds a line to the history.
    async def _add_event(
        self, refund: Refund, event_type: RefundEventType, detail: str | None = None
    ) -> None:
        """Save one step, together with all other changes of this transaction.

        Args:
            refund: The refund.
            event_type: What has happened.
            detail: Short addition without private data.
        """
        self._session.add(
            RefundEvent(refund_id=refund.id, event_type=event_type, detail=detail)
        )
        await self._session.flush()
