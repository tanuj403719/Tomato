"""Read-only queries about one demonstration, for its control center.

Every method takes the session of the visitor and compares it inside the SQL. The
session comes from our own records, never from a request. So there is no way to ask
about somebody else's orders, not even by mistake.

The ID of the session leads to its orders through an index of its own, whichever
customer and restaurant they belong to.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Self

from sqlalchemy import (
    ColumnElement,
    Integer,
    Select,
    String,
    Uuid,
    case,
    cast,
    func,
    literal,
    null,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.core.pagination import (
    Cursor,
    decode_bookmark,
    decode_moment,
    encode_bookmark,
)
from app.exceptions.orders import InvalidCursorError
from app.models import (
    DispatchJob,
    Order,
    OrderStatusHistory,
    OutboxEvent,
    Refund,
    RefundEvent,
    RiderOffer,
)
from app.models.enums import (
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    RefundEventType,
)
from app.repositories.demo_sessions import DemoSession
from app.repositories.orders import take_page

# The timeline covers this many of the newest orders. A visitor could place thousands of
# them, and then every look at the timeline would take longer.
MAX_ACTIVITY_ORDERS = 500


# Lists everything the timeline can show.
class ActivityKind(StrEnum):
    """Something that happened to an order, and for which there is a record.

    The sequence matters: if two things have exactly the same time, the later one in
    this list counts as later.
    """

    PAYMENT_RECEIVED = "PAYMENT_RECEIVED"
    STATUS_CHANGED = "STATUS_CHANGED"
    REFUND_REQUESTED = "REFUND_REQUESTED"
    REFUND_ATTEMPT_FAILED = "REFUND_ATTEMPT_FAILED"
    REFUND_SUCCEEDED = "REFUND_SUCCEEDED"
    REFUND_GAVE_UP = "REFUND_GAVE_UP"
    REFUND_RETRY_REQUESTED = "REFUND_RETRY_REQUESTED"
    EVENT_CREATED = "EVENT_CREATED"
    EVENT_PUBLISHED = "EVENT_PUBLISHED"
    EVENT_REJECTED = "EVENT_REJECTED"
    JOB_CREATED = "JOB_CREATED"
    OFFER_CREATED = "OFFER_CREATED"
    OFFER_EXPIRED = "OFFER_EXPIRED"
    OFFER_ACCEPTED = "OFFER_ACCEPTED"
    OFFER_CANCELLED = "OFFER_CANCELLED"
    JOB_FINISHED = "JOB_FINISHED"


_RANKS = {kind: rank for rank, kind in enumerate(ActivityKind)}

# Where the history of a refund appears in the timeline.
_REFUND_KINDS = {
    ActivityKind.REFUND_REQUESTED: RefundEventType.REQUESTED,
    ActivityKind.REFUND_ATTEMPT_FAILED: RefundEventType.ATTEMPT_FAILED,
    ActivityKind.REFUND_SUCCEEDED: RefundEventType.SUCCEEDED,
    ActivityKind.REFUND_GAVE_UP: RefundEventType.GAVE_UP,
    ActivityKind.REFUND_RETRY_REQUESTED: RefundEventType.RETRY_REQUESTED,
}


# Marks a place in the timeline.
@dataclass(frozen=True)
class ActivityPosition:
    """Where an entry stands. No two entries have the same position.

    Attributes:
        at: Time that decides about the place. For a few kinds, it is not the stored
            time of the entry, see ``_activity_queries``.
        rank: Place of its kind in ``ActivityKind``, for entries of the same moment.
        source_id: ID of the row it comes from, for entries of the same kind.
    """

    at: datetime
    rank: int
    source_id: uuid.UUID

    # Writes the position as text for a URL.
    def encode(self) -> str:
        """Return the position as letters, digits, ``-`` and ``_``."""
        return encode_bookmark(self.at.isoformat(), self.rank, self.source_id)

    # Reads a position that a caller sent back.
    @classmethod
    def decode(cls, text: str) -> Self:
        """Read the text form.

        A changed text only leads to another place in the caller's own timeline.

        Args:
            text: Value received from the caller, which can be anything.

        Raises:
            InvalidCursorError: If the text was not produced by ``encode``.
        """
        try:
            at, rank, source_id = decode_bookmark(text)
            position = cls(decode_moment(at), int(rank), uuid.UUID(source_id))
        except (ValueError, OverflowError):
            raise InvalidCursorError from None
        # PostgreSQL could not even store a very large number.
        if position.rank not in range(len(ActivityKind)):
            raise InvalidCursorError
        return position


# Describes one entry of the timeline.
@dataclass(frozen=True)
class Activity:
    """Something that happened to an order.

    Attributes:
        kind: What happened.
        position: Where it stands in the timeline.
        order_id: Order it happened to.
        occurred_at: The stored time, or None if nobody has stored one.
        rider_id: Rider of an offer, otherwise None.
        order_status: New status of the order, only for ``STATUS_CHANGED``.
        attempts: Attempts to publish an event, or rounds of offers of a finished job.
        reason: Why an order was cancelled, an event was rejected, a refund failed, or a
            search ended without a rider.
    """

    kind: ActivityKind
    position: ActivityPosition
    order_id: uuid.UUID
    occurred_at: datetime | None
    rider_id: uuid.UUID | None
    order_status: OrderStatus | None
    attempts: int | None
    reason: str | None


# Counts the orders that have the same state.
@dataclass(frozen=True)
class OrderGroup:
    """Orders with the same combination of statuses.

    Attributes:
        status: Status of the food.
        payment: Status of the money.
        dispatch: Status of the search for a rider.
        number: How many orders there are.
        first_deadline: The earliest time by which a restaurant must accept one of them,
            or None if none of them has a deadline.
    """

    status: OrderStatus
    payment: PaymentStatus
    dispatch: DispatchStatus
    number: int
    first_deadline: datetime | None


# Counts how far the orders of a demonstration are on their way through the system.
@dataclass(frozen=True)
class PipelineCounts:
    """Numbers for the way PostgreSQL -> outbox -> Redis -> dispatch worker.

    Attributes:
        events_waiting: Events that were not sent to Redis yet.
        events_retrying: Those of them for which an attempt has failed.
        events_published: Events that Redis has confirmed.
        events_rejected: Events that could not be sent and need a person.
        jobs_searching: Orders that are looking for a rider.
        jobs_failing: Those of them whose latest attempt had a technical failure.
        jobs_finished: Searches that are over.
        refunds_retrying: Open refunds for which at least one attempt has failed.
    """

    events_waiting: int
    events_retrying: int
    events_published: int
    events_rejected: int
    jobs_searching: int
    jobs_failing: int
    jobs_finished: int
    refunds_retrying: int


# Holds the stored times of one order.
@dataclass(frozen=True)
class OrderTimes:
    """Moments in the life of an order, all by the clock of PostgreSQL.

    None means that it has not happened, or not yet.
    """

    created_at: datetime
    ready_at: datetime | None
    published_at: datetime | None
    first_offer_at: datetime | None
    winning_offer_at: datetime | None
    accepted_at: datetime | None
    delivered_at: datetime | None


# Collects everything that is stored about one order.
@dataclass(frozen=True)
class OrderTrace:
    """An order with its history, its event, its search, its offers and its refund.

    Attributes:
        order: The order, loaded with ``status_history`` and ``offers``.
        event: The event that announced it to dispatch, or None before READY.
        job: The search for a rider, or None if no worker has received the event yet.
        refund: The refund, or None unless the order was cancelled.
        refund_events: What has happened to the refund, oldest first.
    """

    order: Order
    event: OutboxEvent | None
    job: DispatchJob | None
    refund: Refund | None
    refund_events: Sequence[RefundEvent]


# Limits a query to one demonstration.
def _in_scope(demo: DemoSession) -> ColumnElement[bool]:
    """Return the condition that every query about orders must have.

    Args:
        demo: The visitor's session.
    """
    return Order.demo_session_id == demo.id


# Reads what a demonstration is doing. It never changes anything.
class OperationsRepository:
    """Queries for the control center of one demonstration."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Reads the clock that decides about offers.
    async def current_time(self) -> datetime:
        """Return the time of PostgreSQL at the start of this transaction."""
        return await self._session.scalar(select(func.now()))

    # Counts orders by their state.
    async def count_orders(self, demo: DemoSession) -> list[OrderGroup]:
        """Count the orders of every combination of the three statuses.

        PostgreSQL counts, so at most a few dozen rows are sent, however many orders
        there are.

        Args:
            demo: The visitor's session.

        Returns:
            One group for each combination. Those without orders are left out.
        """
        statuses = (Order.current_status, Order.payment_status, Order.dispatch_status)
        rows = await self._session.execute(
            select(*statuses, func.count(), func.min(Order.acceptance_deadline))
            .where(_in_scope(demo))
            .group_by(*statuses)
        )
        return [OrderGroup(*row) for row in rows]

    # Loads one page of the orders of all restaurants.
    async def list_orders(
        self,
        demo: DemoSession,
        statuses: Sequence[OrderStatus],
        dispatch_statuses: Sequence[DispatchStatus],
        after: Cursor | None,
        limit: int,
    ) -> Sequence[Order]:
        """Load the orders of a demonstration, newest first, with a single query.

        Args:
            demo: The visitor's session.
            statuses: Statuses of the food to include; empty for all.
            dispatch_statuses: Statuses of the search to include; empty for all.
            after: Last order of the previous page, or None for the first page.
            limit: Most orders to load.
        """
        query = select(Order).where(_in_scope(demo))
        if statuses:
            query = query.where(Order.current_status.in_(statuses))
        if dispatch_statuses:
            query = query.where(Order.dispatch_status.in_(dispatch_statuses))
        return (await self._session.scalars(take_page(query, after, limit))).all()

    # Counts events and jobs.
    async def count_pipeline(self, demo: DemoSession) -> PipelineCounts:
        """Count how far the orders are, with a single query.

        Args:
            demo: The visitor's session.
        """
        event, job, refund = OutboxEvent, DispatchJob, Refund
        # An order has one event and one job. distinct() keeps the numbers right even if
        # there were ever more events.
        events = func.count(event.id.distinct())
        jobs = func.count(job.id.distinct())
        is_waiting = event.published_at.is_(None) & event.rejected_at.is_(None)
        is_open = job.finished_at.is_(None)
        row = await self._session.execute(
            select(
                events.filter(is_waiting),
                events.filter(is_waiting, event.attempt_count > 0),
                events.filter(event.published_at.is_not(None)),
                events.filter(event.rejected_at.is_not(None)),
                jobs.filter(is_open),
                jobs.filter(is_open, job.failure_count > 0),
                jobs.filter(~is_open),
                func.count(refund.id.distinct()).filter(
                    refund.refunded_at.is_(None),
                    refund.failed_at.is_(None),
                    refund.failure_count > 0,
                ),
            )
            .select_from(Order)
            .outerjoin(event, event.order_id == Order.id)
            .outerjoin(job, job.order_id == Order.id)
            .outerjoin(refund, refund.order_id == Order.id)
            .where(_in_scope(demo))
        )
        return PipelineCounts(*row.one())

    # Loads everything about one order.
    async def find_order(
        self, demo: DemoSession, order_id: uuid.UUID
    ) -> OrderTrace | None:
        """Load an order with its history, offers, event, job and refund.

        Args:
            demo: The visitor's session.
            order_id: Order to load.

        Returns:
            The order, or None if this demonstration has no such order.
        """
        order = await self._session.scalar(
            select(Order)
            .where(Order.id == order_id, _in_scope(demo))
            .options(selectinload(Order.status_history), selectinload(Order.offers))
        )
        if order is None:
            return None
        event = await self._session.scalar(
            select(OutboxEvent)
            .where(OutboxEvent.order_id == order_id)
            .order_by(OutboxEvent.created_at)
            .limit(1)
        )
        job = await self._session.scalar(
            select(DispatchJob).where(DispatchJob.order_id == order_id)
        )
        refund = await self._session.scalar(
            select(Refund).where(Refund.order_id == order_id)
        )
        refund_events: Sequence[RefundEvent] = ()
        if refund is not None:
            refund_events = (
                await self._session.scalars(
                    select(RefundEvent)
                    .where(RefundEvent.refund_id == refund.id)
                    .order_by(RefundEvent.occurred_at, RefundEvent.id)
                )
            ).all()
        return OrderTrace(order, event, job, refund, refund_events)

    # Reads the stored times of many orders.
    async def list_times(self, demo: DemoSession, limit: int) -> list[OrderTimes]:
        """Load the times of the newest orders with a single query.

        Args:
            demo: The visitor's session.
            limit: Most orders to look at.
        """
        recent = (
            select(Order.id, Order.created_at)
            .where(_in_scope(demo))
            .order_by(Order.created_at.desc(), Order.id.desc())
            .limit(limit)
            .cte("recent")
        )

        # Finds the earliest time of a kind for each order.
        def first(column: Any, *conditions: Any) -> Any:
            """Build a subquery that returns the smallest value of a column.

            Args:
                column: Time of a table with an ``order_id``.
                *conditions: Which rows count.
            """
            return (
                select(func.min(column))
                .where(column.class_.order_id == recent.c.id, *conditions)
                .scalar_subquery()
            )

        changed_at, new_status = (
            OrderStatusHistory.changed_at,
            OrderStatusHistory.new_status,
        )
        won = aliased(RiderOffer)
        rows = await self._session.execute(
            select(
                recent.c.created_at,
                first(changed_at, new_status == OrderStatus.READY).label("ready_at"),
                first(OutboxEvent.published_at).label("published_at"),
                first(RiderOffer.offered_at).label("first_offer_at"),
                won.offered_at.label("winning_offer_at"),
                won.responded_at.label("accepted_at"),
                first(changed_at, new_status == OrderStatus.DELIVERED).label(
                    "delivered_at"
                ),
            )
            .select_from(recent)
            # A unique index allows only one accepted offer per order.
            .outerjoin(
                won,
                (won.order_id == recent.c.id) & (won.status == OfferStatus.ACCEPTED),
            )
        )
        return [OrderTimes(**row._mapping) for row in rows]

    # Reads one page of the timeline.
    async def list_activity(
        self,
        demo: DemoSession,
        kinds: Sequence[ActivityKind],
        order_id: uuid.UUID | None,
        after: ActivityPosition | None,
        limit: int,
    ) -> list[Activity]:
        """Collect what has happened from the tables that recorded it, newest first.

        There is no separate log of events. Each kind has a query of its own, and
        PostgreSQL puts the results together.

        Args:
            demo: The visitor's session.
            kinds: Kinds to include; empty for all of them.
            order_id: Only this order, or None for all.
            after: Last entry of the previous page, or None for the first page.
            limit: Most entries to load.
        """
        recent = select(
            Order.id, Order.paid_at, Order.cancellation_reason, Order.rejection_reason
        ).where(_in_scope(demo))
        if order_id is not None:
            recent = recent.where(Order.id == order_id)
        orders = (
            recent.order_by(Order.created_at.desc(), Order.id.desc())
            .limit(MAX_ACTIVITY_ORDERS)
            .cte("recent")
        )
        everything = union_all(
            *(
                query
                for kind, query in _activity_queries(orders).items()
                if not kinds or kind in kinds
            )
        ).subquery()
        place = tuple_(everything.c.position, everything.c.rank, everything.c.source_id)
        query = select(everything).order_by(
            everything.c.position.desc(),
            everything.c.rank.desc(),
            everything.c.source_id.desc(),
        )
        if after is not None:
            query = query.where(place < tuple_(after.at, after.rank, after.source_id))
        rows = await self._session.execute(query.limit(limit))
        ranked_kinds = list(ActivityKind)
        return [
            Activity(
                kind=ranked_kinds[row.rank],
                position=ActivityPosition(row.position, row.rank, row.source_id),
                order_id=row.order_id,
                occurred_at=row.occurred_at,
                rider_id=row.rider_id,
                order_status=OrderStatus(row.order_status)
                if row.order_status
                else None,
                attempts=row.attempts,
                reason=row.reason,
            )
            for row in rows
        ]


# Says where each kind of entry comes from.
def _activity_queries(orders: Any) -> dict[ActivityKind, Select[Any]]:
    """Build one query per kind. All return the same columns, as UNION ALL requires.

    An acceptance is one transaction with several rows. Some of them contain the moment
    of the change, others the moment at which the transaction began, a few milliseconds
    earlier. Sorted by these times alone, the search would end before the acceptance
    that ended it. Therefore, such entries are placed behind their cause. The time that
    is shown is always the stored one.

    Args:
        orders: The orders to look at, with ``id``, ``paid_at`` and the two reasons.
    """
    history, event, job, offer = (
        OrderStatusHistory,
        OutboxEvent,
        DispatchJob,
        RiderOffer,
    )
    winner = aliased(RiderOffer)

    # Finds the acceptance that ended a search.
    def accepted_at(order_id: Any) -> Any:
        """Return a subquery with the time at which a rider accepted an order, if any.

        Args:
            order_id: Column with the order.
        """
        return (
            select(winner.responded_at)
            .where(winner.order_id == order_id, winner.status == OfferStatus.ACCEPTED)
            .scalar_subquery()
        )

    # Builds one of the queries.
    def entry(
        kind: ActivityKind,
        source: Any,
        occurred_at: Any,
        *conditions: Any,
        position: Any = None,
        rider_id: Any = None,
        order_status: Any = None,
        attempts: Any = None,
        reason: Any = None,
    ) -> Select[Any]:
        """Return the query of one kind.

        Args:
            kind: Kind of the entries.
            source: Table that recorded them, or None for the orders themselves.
            occurred_at: Column with the stored time. SQL NULL if there is none.
            *conditions: Which rows count.
            position: Time that decides about the place, if it is another one.
            rider_id: Column with the rider.
            order_status: Column with the new status.
            attempts: Column with a number.
            reason: Column with a short text.
        """
        source_id = orders.c.id if source is None else source.id
        query = select(
            literal(_RANKS[kind], Integer).label("rank"),
            source_id.label("source_id"),
            orders.c.id.label("order_id"),
            occurred_at.label("occurred_at"),
            (occurred_at if position is None else position).label("position"),
            cast(null() if rider_id is None else rider_id, Uuid).label("rider_id"),
            cast(null() if order_status is None else order_status, String).label(
                "order_status"
            ),
            cast(null() if attempts is None else attempts, Integer).label("attempts"),
            cast(null() if reason is None else reason, String).label("reason"),
        ).select_from(orders)
        if source is RefundEvent:
            # Knows its refund, and the refund knows the order.
            query = query.join(Refund, Refund.order_id == orders.c.id).join(
                source, source.refund_id == Refund.id
            )
        elif source is not None:
            query = query.join(source, source.order_id == orders.c.id)
        return query.where(*conditions)

    refunds = {
        kind: entry(
            kind,
            RefundEvent,
            RefundEvent.occurred_at,
            RefundEvent.event_type == event_type,
            # The receipt after a success is of no interest here.
            reason=None
            if event_type is RefundEventType.SUCCEEDED
            else RefundEvent.detail,
        )
        for kind, event_type in _REFUND_KINDS.items()
    }
    return refunds | {
        ActivityKind.PAYMENT_RECEIVED: entry(
            ActivityKind.PAYMENT_RECEIVED,
            None,
            orders.c.paid_at,
            orders.c.paid_at.is_not(None),
        ),
        ActivityKind.STATUS_CHANGED: entry(
            ActivityKind.STATUS_CHANGED,
            history,
            history.changed_at,
            order_status=history.new_status,
            # For example "RESTAURANT_REJECTED: KITCHEN_TOO_BUSY".
            reason=case(
                (
                    history.new_status == OrderStatus.CANCELLED,
                    func.concat_ws(
                        ": ", orders.c.cancellation_reason, orders.c.rejection_reason
                    ),
                )
            ),
        ),
        ActivityKind.EVENT_CREATED: entry(
            ActivityKind.EVENT_CREATED,
            event,
            event.created_at,
            # greatest() ignores NULL.
            position=func.greatest(
                event.created_at,
                select(func.min(history.changed_at))
                .where(
                    history.order_id == event.order_id,
                    history.new_status == OrderStatus.READY,
                )
                .scalar_subquery(),
            ),
        ),
        ActivityKind.EVENT_PUBLISHED: entry(
            ActivityKind.EVENT_PUBLISHED,
            event,
            event.published_at,
            event.published_at.is_not(None),
            attempts=event.attempt_count,
        ),
        ActivityKind.EVENT_REJECTED: entry(
            ActivityKind.EVENT_REJECTED,
            event,
            event.rejected_at,
            event.rejected_at.is_not(None),
            reason=event.last_error,
        ),
        ActivityKind.JOB_CREATED: entry(ActivityKind.JOB_CREATED, job, job.created_at),
        ActivityKind.OFFER_CREATED: entry(
            ActivityKind.OFFER_CREATED, offer, offer.offered_at, rider_id=offer.rider_id
        ),
        ActivityKind.OFFER_EXPIRED: entry(
            ActivityKind.OFFER_EXPIRED,
            offer,
            # The stored deadline. When a worker noticed it is not recorded.
            offer.expires_at,
            offer.status == OfferStatus.EXPIRED,
            rider_id=offer.rider_id,
        ),
        ActivityKind.OFFER_ACCEPTED: entry(
            ActivityKind.OFFER_ACCEPTED,
            offer,
            offer.responded_at,
            offer.status == OfferStatus.ACCEPTED,
            rider_id=offer.rider_id,
        ),
        # Nobody stores when an offer was cancelled, so there is no time. It stands
        # beside the acceptance that ended it: both belong to the same transaction.
        ActivityKind.OFFER_CANCELLED: entry(
            ActivityKind.OFFER_CANCELLED,
            offer,
            cast(null(), offer.offered_at.type),
            offer.status == OfferStatus.CANCELLED,
            position=func.coalesce(accepted_at(offer.order_id), offer.offered_at),
            rider_id=offer.rider_id,
        ),
        ActivityKind.JOB_FINISHED: entry(
            ActivityKind.JOB_FINISHED,
            job,
            job.finished_at,
            job.finished_at.is_not(None),
            position=func.greatest(job.finished_at, accepted_at(job.order_id)),
            attempts=job.offer_round,
            reason=job.last_error,
        ),
    }
