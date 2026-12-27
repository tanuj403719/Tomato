"""Numbers about all queues in PostgreSQL, across all demonstrations.

Only operators may see them. Every query uses an index that contains just the unfinished
rows, so its cost depends on the backlog and not on the number of past orders.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DispatchJob, OutboxEvent, Refund, RejectedMessage, RiderOffer
from app.models.enums import OfferStatus

# Rejected messages are rare. Counting stops here, so the answer is always quick.
MAX_REJECTED_COUNTED = 1000
# Most different reasons for failures in one answer.
_MAX_REASONS = 5


# Describes the way from PostgreSQL to Redis.
@dataclass(frozen=True)
class OutboxBacklog:
    """Events that Redis has not confirmed yet.

    Attributes:
        waiting: All of them.
        due: Those that a publisher should take right now. A few are normal. A growing
            number means that no publisher is working, or too few.
        retrying: Those for which at least one attempt has failed.
        oldest_age_seconds: Age of the oldest one, or None if there is none.
    """

    waiting: int
    due: int
    retrying: int
    oldest_age_seconds: float | None


# Describes the searches for riders.
@dataclass(frozen=True)
class JobBacklog:
    """Dispatch jobs that are not finished.

    Attributes:
        unfinished: Orders that are still looking for a rider. Most of them wait for an
            answer, so this alone is no sign of a problem.
        due: Jobs whose next step should happen right now.
        failing: Jobs whose latest attempt ended with a technical failure.
        reasons: The most frequent reasons of those failures, with their numbers.
    """

    unfinished: int
    due: int
    failing: int
    reasons: Sequence[tuple[str, int]]


# Describes the open questions to riders.
@dataclass(frozen=True)
class OfferBacklog:
    """Offers without an answer.

    Attributes:
        open: Those that can still be accepted.
        overdue: Those whose time is over, but that no worker has closed yet.
    """

    open: int
    overdue: int


# Describes the money that must go back to customers.
@dataclass(frozen=True)
class RefundBacklog:
    """Refunds that are not done.

    Attributes:
        open: Those that a worker takes care of.
        due: Those that a worker should try right now.
        retrying: Open ones for which at least one attempt has failed.
        failed: Those for which all attempts have failed. They need a person.
    """

    open: int
    due: int
    retrying: int
    failed: int


# Describes messages that need a person.
@dataclass(frozen=True)
class RejectedMessages:
    """Messages that the dispatch workers could not use.

    Attributes:
        count: Their number, at most ``MAX_REJECTED_COUNTED``.
        latest_at: When the latest one was rejected, or None if there is none.
    """

    count: int
    latest_at: datetime | None


# Collects everything that PostgreSQL knows.
@dataclass(frozen=True)
class DatabaseMetrics:
    """All queues at the same moment."""

    outbox: OutboxBacklog
    jobs: JobBacklog
    offers: OfferBacklog
    refunds: RefundBacklog
    rejected: RejectedMessages


# Reads the queues of the whole system.
class SystemMetricsRepository:
    """Queries without a filter by demonstration. Never use them for visitors."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Reads all numbers.
    async def read(self) -> DatabaseMetrics:
        """Load the state of all queues with six short queries."""
        return DatabaseMetrics(
            outbox=await self._read_outbox(),
            jobs=await self._read_jobs(),
            offers=await self._read_offers(),
            refunds=await self._read_refunds(),
            rejected=await self._read_rejected(),
        )

    # Reads the outbox.
    async def _read_outbox(self) -> OutboxBacklog:
        """Count the events that wait for a publisher."""
        number = func.count()
        row = (
            await self._session.execute(
                select(
                    number,
                    number.filter(OutboxEvent.available_at <= func.now()),
                    number.filter(OutboxEvent.attempt_count > 0),
                    func.extract(
                        "epoch", func.now() - func.min(OutboxEvent.created_at)
                    ),
                ).where(
                    OutboxEvent.published_at.is_(None),
                    OutboxEvent.rejected_at.is_(None),
                )
            )
        ).one()
        waiting, due, retrying, age = row
        return OutboxBacklog(
            waiting, due, retrying, None if age is None else max(0.0, float(age))
        )

    # Reads the jobs.
    async def _read_jobs(self) -> JobBacklog:
        """Count the unfinished searches, and why some of them fail."""
        number = func.count()
        is_failing = DispatchJob.failure_count > 0
        unfinished, due, failing = (
            await self._session.execute(
                select(
                    number,
                    number.filter(DispatchJob.available_at <= func.now()),
                    number.filter(is_failing),
                ).where(DispatchJob.finished_at.is_(None))
            )
        ).one()
        reasons = await self._session.execute(
            select(func.coalesce(DispatchJob.last_error, "Unknown"), number)
            .where(DispatchJob.finished_at.is_(None), is_failing)
            .group_by(DispatchJob.last_error)
            .order_by(number.desc(), DispatchJob.last_error)
            .limit(_MAX_REASONS)
        )
        return JobBacklog(
            unfinished, due, failing, [(reason, count) for reason, count in reasons]
        )

    # Reads the offers.
    async def _read_offers(self) -> OfferBacklog:
        """Count the offers without an answer."""
        number = func.count()
        is_open = RiderOffer.expires_at > func.now()
        row = await self._session.execute(
            select(number.filter(is_open), number.filter(~is_open)).where(
                RiderOffer.status == OfferStatus.PENDING
            )
        )
        return OfferBacklog(*row.one())

    # Reads the refunds.
    async def _read_refunds(self) -> RefundBacklog:
        """Count the refunds that are open or have failed, each with its own index."""
        number = func.count()
        failed = select(number).select_from(Refund).where(Refund.failed_at.is_not(None))
        row = await self._session.execute(
            select(
                number,
                number.filter(Refund.available_at <= func.now()),
                number.filter(Refund.failure_count > 0),
                failed.scalar_subquery(),
            ).where(Refund.refunded_at.is_(None), Refund.failed_at.is_(None))
        )
        return RefundBacklog(*row.one())

    # Reads the messages that need a person.
    async def _read_rejected(self) -> RejectedMessages:
        """Count the rejected messages, up to the limit."""
        some = (
            select(literal(1))
            .select_from(RejectedMessage)
            .limit(MAX_REJECTED_COUNTED)
            .subquery()
        )
        row = await self._session.execute(
            select(
                select(func.count()).select_from(some).scalar_subquery(),
                select(func.max(RejectedMessage.rejected_at)).scalar_subquery(),
            )
        )
        return RejectedMessages(*row.one())
