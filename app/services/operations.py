"""What the control center of a demonstration shows."""

import logging
import statistics
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Cursor
from app.db.postgres import read_only_transaction
from app.exceptions.orders import OrderNotFoundError
from app.models import Order, Rider
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.demo_sessions import DemoSession
from app.repositories.operations import (
    Activity,
    ActivityKind,
    ActivityPosition,
    OperationsRepository,
    OrderTimes,
    OrderTrace,
    PipelineCounts,
)
from app.repositories.rider_locations import RiderLocationRepository, RiderPosition
from app.repositories.rider_offers import RiderOfferRepository
from app.repositories.riders import RiderRepository

logger = logging.getLogger(__name__)

# Timings are calculated from this many of the newest orders.
MAX_TIMED_ORDERS = 200

_FINAL_STATUSES = {OrderStatus.DELIVERED, OrderStatus.CANCELLED}
# The search has begun or is about to, and there is no rider yet.
_SEARCH_STATUSES = {
    DispatchStatus.NOT_STARTED,
    DispatchStatus.SEARCHING,
    DispatchStatus.OFFER_PENDING,
}


# Describes a rider in the fleet.
@dataclass(frozen=True)
class FleetRider:
    """What PostgreSQL and Redis know about one rider.

    Attributes:
        rider: The stored rider.
        active_orders: Orders the rider is carrying.
        open_offers: Offers the rider can accept right now.
        position: Last known position, or None if there is none.
    """

    rider: Rider
    active_orders: int
    open_offers: int
    position: RiderPosition | None

    # Tells how much the rider can still take.
    @property
    def free_capacity(self) -> int:
        """Return the number of further orders, never less than zero."""
        return max(0, self.rider.capacity - self.active_orders)


# Describes all riders of a demonstration.
@dataclass(frozen=True)
class Fleet:
    """The riders at one moment.

    Attributes:
        measured_at: Time of PostgreSQL.
        riders: The riders, sorted by name.
        is_presence_known: False if Redis did not answer. Then nobody knows who is
            online and where, and every ``position`` is None for that reason.
    """

    measured_at: datetime
    riders: Sequence[FleetRider]
    is_presence_known: bool


# Describes a demonstration in a few numbers.
@dataclass(frozen=True)
class Overview:
    """The most important numbers, all from the same moment.

    Attributes:
        fleet: The riders.
        orders: Number of orders by status of the food.
        payments: Number of orders by status of the money.
        searches: Number of orders by status of the search for a rider.
        awaiting_acceptance: Paid orders that no restaurant has answered yet.
        first_deadline: When the first of them will be cancelled, or None.
        awaiting_assignment: Orders that are READY and have no rider yet.
        pipeline: How far the events and searches are.
    """

    fleet: Fleet
    orders: Mapping[OrderStatus, int]
    payments: Mapping[PaymentStatus, int]
    searches: Mapping[DispatchStatus, int]
    awaiting_acceptance: int
    first_deadline: datetime | None
    awaiting_assignment: int
    pipeline: PipelineCounts

    # Counts what is not finished.
    @property
    def active_orders(self) -> int:
        """Return the number of orders that are neither delivered nor cancelled."""
        return sum(
            number
            for status, number in self.orders.items()
            if status not in _FINAL_STATUSES
        )


# Lists the durations that can be measured.
class TimingName(StrEnum):
    """A stretch between two stored times of an order."""

    READY_TO_PUBLISHED = "READY_TO_PUBLISHED"
    READY_TO_FIRST_OFFER = "READY_TO_FIRST_OFFER"
    READY_TO_ASSIGNED = "READY_TO_ASSIGNED"
    OFFER_TO_ACCEPTED = "OFFER_TO_ACCEPTED"
    CREATED_TO_DELIVERED = "CREATED_TO_DELIVERED"


# Where each stretch begins and ends.
_STRETCHES: Mapping[
    TimingName,
    tuple[
        Callable[[OrderTimes], datetime | None], Callable[[OrderTimes], datetime | None]
    ],
] = {
    TimingName.READY_TO_PUBLISHED: (lambda t: t.ready_at, lambda t: t.published_at),
    TimingName.READY_TO_FIRST_OFFER: (lambda t: t.ready_at, lambda t: t.first_offer_at),
    TimingName.READY_TO_ASSIGNED: (lambda t: t.ready_at, lambda t: t.accepted_at),
    TimingName.OFFER_TO_ACCEPTED: (
        lambda t: t.winning_offer_at,
        lambda t: t.accepted_at,
    ),
    TimingName.CREATED_TO_DELIVERED: (lambda t: t.created_at, lambda t: t.delivered_at),
}


# Summarizes one stretch.
@dataclass(frozen=True)
class Timing:
    """How long a stretch took.

    There are no percentiles. A demonstration has a handful of orders, and "the 99th
    percentile of six" would only be another name for the largest one.

    Attributes:
        name: The stretch.
        count: Orders that have both times. The other values are None if it is zero.
        shortest_ms: Smallest duration.
        median_ms: Half of the orders were faster, half were slower.
        longest_ms: Largest duration.
    """

    name: TimingName
    count: int
    shortest_ms: int | None = None
    median_ms: int | None = None
    longest_ms: int | None = None


# Summarizes all stretches.
@dataclass(frozen=True)
class DispatchTimings:
    """Durations of the newest orders.

    Attributes:
        measured_at: Time of PostgreSQL.
        orders: Number of orders that were looked at, finished or not.
        first_order_at: When the oldest of them was placed, or None without orders.
        timings: One entry per stretch.
    """

    measured_at: datetime
    orders: int
    first_order_at: datetime | None
    timings: Sequence[Timing]


# Calculates one stretch.
def summarize_timing(name: TimingName, orders: Sequence[OrderTimes]) -> Timing:
    """Measure a stretch in all orders that have reached its end.

    Both times come from the clock of PostgreSQL, so their difference is meaningful.

    Args:
        name: The stretch.
        orders: Stored times of the orders.
    """
    start, end = _STRETCHES[name]
    durations = [
        (ended - started).total_seconds() * 1000
        for started, ended in ((start(order), end(order)) for order in orders)
        if started is not None and ended is not None
    ]
    if not durations:
        return Timing(name, 0)
    return Timing(
        name,
        len(durations),
        shortest_ms=round(min(durations)),
        median_ms=round(statistics.median(durations)),
        longest_ms=round(max(durations)),
    )


# Answers the questions of the control center.
class OperationsService:
    """Reads the state of one demonstration. It never changes anything.

    Every method receives the session that was found through the visitor's cookie. No
    method accepts a session ID from outside.
    """

    # Stores the sources.
    def __init__(
        self,
        database: AsyncSession,
        locations: RiderLocationRepository,
    ) -> None:
        """Create the service.

        Args:
            database: Database session of the request.
            locations: Rider positions in Redis.
        """
        self._database = database
        self._locations = locations
        self._operations = OperationsRepository(database)
        self._riders = RiderRepository(database)
        self._offers = RiderOfferRepository(database)

    # Collects the numbers for the first page.
    async def read_overview(self, demo: DemoSession) -> Overview:
        """Return the state of a demonstration in numbers.

        Args:
            demo: The visitor's session.
        """
        # Asked first: a rider who comes online meanwhile is missing for a moment. The
        # connection to PostgreSQL is not kept while Redis works.
        positions = await self._find_positions(demo)
        async with read_only_transaction(self._database):
            fleet = await self._load_fleet(demo, positions)
            groups = await self._operations.count_orders(demo)
            pipeline = await self._operations.count_pipeline(demo)
        orders: Counter[OrderStatus] = Counter()
        payments: Counter[PaymentStatus] = Counter()
        searches: Counter[DispatchStatus] = Counter()
        awaiting_rider = 0
        for group in groups:
            orders[group.status] += group.number
            payments[group.payment] += group.number
            searches[group.dispatch] += group.number
            if group.status is OrderStatus.READY and group.dispatch in _SEARCH_STATUSES:
                awaiting_rider += group.number
        undecided = [
            group
            for group in groups
            if group.status is OrderStatus.PLACED
            and group.payment is PaymentStatus.SUCCEEDED
        ]
        deadlines = [group.first_deadline for group in undecided]
        return Overview(
            fleet=fleet,
            orders=orders,
            payments=payments,
            searches=searches,
            awaiting_acceptance=sum(group.number for group in undecided),
            first_deadline=min(filter(None, deadlines), default=None),
            awaiting_assignment=awaiting_rider,
            pipeline=pipeline,
        )

    # Describes the riders.
    async def read_fleet(self, demo: DemoSession) -> Fleet:
        """Return the riders with position, presence, load and offers.

        Three queries and one question to Redis are enough, however many riders there
        are.

        Args:
            demo: The visitor's session.
        """
        positions = await self._find_positions(demo)
        async with read_only_transaction(self._database):
            return await self._load_fleet(demo, positions)

    # Lists orders.
    async def list_orders(
        self,
        demo: DemoSession,
        statuses: Sequence[OrderStatus],
        dispatch_statuses: Sequence[DispatchStatus],
        after: Cursor | None,
        limit: int,
    ) -> tuple[Sequence[Order], Cursor | None]:
        """Return a page of the orders of all restaurants, newest first.

        Args:
            demo: The visitor's session.
            statuses: Statuses of the food to include; empty for all.
            dispatch_statuses: Statuses of the search to include; empty for all.
            after: Where the previous page ended, or None for the first page.
            limit: Most orders on the page.

        Returns:
            The orders, and where this page ends, or None if it is the last one.
        """
        async with read_only_transaction(self._database):
            # One more than needed shows whether there is another page.
            orders = await self._operations.list_orders(
                demo, statuses, dispatch_statuses, after, limit + 1
            )
        page = orders[:limit]
        if len(orders) == len(page):
            return page, None
        return page, Cursor(page[-1].created_at, page[-1].id)

    # Describes one order in full.
    async def trace_order(self, demo: DemoSession, order_id: uuid.UUID) -> OrderTrace:
        """Return an order with everything that has happened to it.

        Args:
            demo: The visitor's session.
            order_id: Order from the URL.

        Raises:
            OrderNotFoundError: If this demonstration has no such order. Whether it
                exists elsewhere is not revealed.
        """
        async with read_only_transaction(self._database):
            trace = await self._operations.find_order(demo, order_id)
        if trace is None:
            raise OrderNotFoundError
        return trace

    # Lists what has happened.
    async def list_activity(
        self,
        demo: DemoSession,
        kinds: Sequence[ActivityKind],
        order_id: uuid.UUID | None,
        after: ActivityPosition | None,
        limit: int,
    ) -> tuple[Sequence[Activity], ActivityPosition | None]:
        """Return a page of the timeline, newest first.

        Args:
            demo: The visitor's session.
            kinds: Kinds to include; empty for all.
            order_id: Only this order, or None for all. An order of somebody else leads
                to an empty timeline.
            after: Where the previous page ended, or None for the first page.
            limit: Most entries on the page.

        Returns:
            The entries, and where this page ends, or None if it is the last one.
        """
        async with read_only_transaction(self._database):
            entries = await self._operations.list_activity(
                demo, kinds, order_id, after, limit + 1
            )
        page = entries[:limit]
        return page, page[-1].position if len(entries) > len(page) else None

    # Measures how fast dispatch was.
    async def read_timings(self, demo: DemoSession) -> DispatchTimings:
        """Return how long the steps of the newest orders took.

        Args:
            demo: The visitor's session.
        """
        async with read_only_transaction(self._database):
            measured_at = await self._operations.current_time()
            orders = await self._operations.list_times(demo, MAX_TIMED_ORDERS)
        return DispatchTimings(
            measured_at=measured_at,
            orders=len(orders),
            first_order_at=min((order.created_at for order in orders), default=None),
            timings=[summarize_timing(name, orders) for name in TimingName],
        )

    # Asks Redis where the riders are.
    async def _find_positions(
        self, demo: DemoSession
    ) -> Mapping[uuid.UUID, RiderPosition] | None:
        """Return the positions of the riders, or None if nobody knows.

        Args:
            demo: The visitor's session.
        """
        try:
            return await self._locations.for_scope(demo.id).find_many(demo.rider_ids)
        except (RedisError, OSError) as error:
            logger.warning(
                "Rider presence unavailable",
                extra={"error_type": type(error).__name__},
            )
            return None

    # Puts the riders together.
    async def _load_fleet(
        self,
        demo: DemoSession,
        positions: Mapping[uuid.UUID, RiderPosition] | None,
    ) -> Fleet:
        """Load the riders inside the transaction of the caller.

        Args:
            demo: The visitor's session.
            positions: What Redis said, or None if it did not answer.
        """
        measured_at = await self._operations.current_time()
        loads = await self._riders.list_with_active_orders(demo.rider_ids, demo.id)
        open_offers = await self._offers.count_open(demo.rider_ids)
        return Fleet(
            measured_at=measured_at,
            riders=[
                FleetRider(
                    rider=rider,
                    active_orders=active_orders,
                    open_offers=open_offers.get(rider.id, 0),
                    position=(positions or {}).get(rider.id),
                )
                for rider, active_orders in loads
            ],
            is_presence_known=positions is not None,
        )
