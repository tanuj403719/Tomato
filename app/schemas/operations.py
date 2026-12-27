"""Response formats of the control center.

Two rules hold everywhere. A value that could not be read is null, never zero. And every
time is the one that was stored, never a guess.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Self

from pydantic import BaseModel, Field, SecretStr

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
    CancellationReason,
    DispatchStatus,
    OfferStatus,
    OrderStatus,
    PaymentStatus,
    RefundEventType,
    RejectionReason,
)
from app.repositories.operations import (
    MAX_ACTIVITY_ORDERS,
    Activity,
    ActivityKind,
    OrderTrace,
)
from app.repositories.redis_streams import StreamState
from app.repositories.system_metrics import (
    MAX_REJECTED_COUNTED,
    JobBacklog,
    OfferBacklog,
    OutboxBacklog,
    RefundBacklog,
    RejectedMessages,
)
from app.repositories.worker_heartbeats import WorkerInstance, WorkerType
from app.schemas.common import Location
from app.services.operations import (
    MAX_TIMED_ORDERS,
    DispatchTimings,
    Fleet,
    FleetRider,
    Overview,
    TimingName,
)
from app.services.system_monitor import (
    QueueReading,
    WorkerReading,
    WorkerState,
    WorkerStatus,
    judge_instance,
)

# Most processes of one kind that are listed one by one.
MAX_LISTED_INSTANCES = 10


# Describes who is online.
class PresenceCounts(BaseModel):
    """The riders of a demonstration in numbers."""

    total: int
    online: int | None = Field(
        description="Null if Redis did not answer. Then nobody knows."
    )
    offline: int | None


# Describes how much the riders can carry.
class CapacityCounts(BaseModel):
    """The places of all riders together. One place is one order."""

    total: int
    occupied: int = Field(description="Assigned orders that are not delivered")
    free: int = Field(description="Total without occupied, also of offline riders")
    free_online: int | None = Field(
        description="Free places of riders who are online, or null if nobody knows"
    )


# Describes the orders in numbers.
class OrderCounts(BaseModel):
    """The orders of a demonstration by state."""

    total: int
    active: int = Field(description="Neither delivered nor cancelled")
    awaiting_acceptance: int = Field(
        description="Paid, and the restaurant has not answered yet"
    )
    next_acceptance_deadline: datetime | None = Field(
        description="When the first of them will be cancelled. Null if none is waiting"
    )
    awaiting_assignment: int = Field(
        description="READY, and the search for a rider is not over"
    )
    assigned: int = Field(description="A rider has them, but not delivered them yet")
    delivered: int
    cancelled: int
    by_status: dict[OrderStatus, int] = Field(
        description="Status of the food. Contains every status, also with zero."
    )


# Describes the money of cancelled orders.
class RefundCounts(BaseModel):
    """The refunds of a demonstration by state."""

    pending: int = Field(
        description="Not given back yet, including those that are tried again"
    )
    retrying: int = Field(description="Pending ones with at least one failed attempt")
    completed: int
    failed: int = Field(description="All attempts have failed. A person must help.")


# Describes how far the orders are on their way through the system.
class PipelineResponse(BaseModel):
    """PostgreSQL -> outbox -> Redis Streams -> dispatch worker."""

    events_waiting: int = Field(description="Not confirmed by Redis yet")
    events_retrying: int = Field(description="Those with at least one failed attempt")
    events_published: int
    events_rejected: int
    jobs_searching: int = Field(description="Orders that are looking for a rider")
    jobs_failing: int = Field(
        description="Those whose latest attempt had a technical failure"
    )
    jobs_finished: int


# Describes a demonstration in numbers.
class OverviewResponse(BaseModel):
    """The most important numbers of the visitor's own demonstration."""

    measured_at: datetime = Field(description="All numbers belong to this moment")
    riders: PresenceCounts
    capacity: CapacityCounts
    orders: OrderCounts
    refunds: RefundCounts
    open_offers: int = Field(description="Offers that a rider can accept right now")
    pipeline: PipelineResponse

    # Translates the numbers of the service.
    @classmethod
    def from_overview(cls, overview: Overview) -> Self:
        """Build the response.

        Args:
            overview: State of the demonstration.
        """
        fleet = overview.fleet
        riders = fleet.riders
        online = [rider for rider in riders if _is_online(rider)]
        is_known = fleet.is_presence_known
        orders, pipeline = overview.orders, overview.pipeline
        payments = overview.payments
        return cls(
            measured_at=fleet.measured_at,
            riders=PresenceCounts(
                total=len(riders),
                online=len(online) if is_known else None,
                offline=len(riders) - len(online) if is_known else None,
            ),
            capacity=CapacityCounts(
                total=sum(rider.rider.capacity for rider in riders),
                occupied=sum(rider.active_orders for rider in riders),
                free=sum(rider.free_capacity for rider in riders),
                free_online=sum(rider.free_capacity for rider in online)
                if is_known
                else None,
            ),
            orders=OrderCounts(
                total=sum(orders.values()),
                active=overview.active_orders,
                awaiting_acceptance=overview.awaiting_acceptance,
                next_acceptance_deadline=overview.first_deadline,
                awaiting_assignment=overview.awaiting_assignment,
                assigned=overview.searches.get(DispatchStatus.ASSIGNED, 0),
                delivered=orders.get(OrderStatus.DELIVERED, 0),
                cancelled=orders.get(OrderStatus.CANCELLED, 0),
                by_status={status: orders.get(status, 0) for status in OrderStatus},
            ),
            refunds=RefundCounts(
                pending=payments.get(PaymentStatus.REFUND_PENDING, 0),
                retrying=pipeline.refunds_retrying,
                completed=payments.get(PaymentStatus.REFUNDED, 0),
                failed=payments.get(PaymentStatus.REFUND_FAILED, 0),
            ),
            open_offers=sum(rider.open_offers for rider in riders),
            pipeline=PipelineResponse(
                events_waiting=pipeline.events_waiting,
                events_retrying=pipeline.events_retrying,
                events_published=pipeline.events_published,
                events_rejected=pipeline.events_rejected,
                jobs_searching=pipeline.jobs_searching,
                jobs_failing=pipeline.jobs_failing,
                jobs_finished=pipeline.jobs_finished,
            ),
        )


# Tells whether a rider counts as online.
def _is_online(rider: FleetRider) -> bool:
    """Return whether a location arrived recently enough.

    Args:
        rider: Rider with the position from Redis, if there is one.
    """
    return rider.position is not None and rider.position.is_online


# Describes one rider of the fleet.
class FleetRiderResponse(BaseModel):
    """A rider with load and presence, which are two different things.

    An offline rider can still carry orders, and an online one can be full.
    """

    id: uuid.UUID
    name: str
    capacity: int = Field(description="Most orders the rider may carry at once")
    active_orders: int
    free_capacity: int
    open_offers: int
    is_online: bool | None = Field(description="Null if Redis did not answer")
    location: Location | None = Field(description="Last known position, may be old")
    last_seen_at: datetime | None = Field(description="Time of that position")

    # Translates one rider.
    @classmethod
    def from_rider(cls, rider: FleetRider, is_presence_known: bool) -> Self:
        """Build the description of a rider.

        Args:
            rider: What PostgreSQL and Redis know.
            is_presence_known: False if Redis did not answer.
        """
        position = rider.position
        return cls(
            id=rider.rider.id,
            name=rider.rider.name,
            capacity=rider.rider.capacity,
            active_orders=rider.active_orders,
            free_capacity=rider.free_capacity,
            open_offers=rider.open_offers,
            is_online=_is_online(rider) if is_presence_known else None,
            location=Location(lat=position.latitude, lng=position.longitude)
            if position
            else None,
            last_seen_at=position.last_seen_at if position else None,
        )


# Describes the whole fleet.
class FleetResponse(BaseModel):
    """The riders of the visitor's own demonstration."""

    measured_at: datetime
    is_presence_known: bool = Field(
        description="False if Redis did not answer. Then all presence values are null."
    )
    online_timeout_seconds: float = Field(
        description="A rider without a location for this long counts as offline"
    )
    search_radius_km: float = Field(
        description="How far from the restaurant dispatch looks for riders"
    )
    riders: list[FleetRiderResponse]

    # Translates the fleet.
    @classmethod
    def from_fleet(
        cls, fleet: Fleet, online_timeout_seconds: float, search_radius_km: float
    ) -> Self:
        """Build the response.

        Args:
            fleet: The riders.
            online_timeout_seconds: Configured limit.
            search_radius_km: Configured radius.
        """
        return cls(
            measured_at=fleet.measured_at,
            is_presence_known=fleet.is_presence_known,
            online_timeout_seconds=online_timeout_seconds,
            search_radius_km=search_radius_km,
            riders=[
                FleetRiderResponse.from_rider(rider, fleet.is_presence_known)
                for rider in fleet.riders
            ],
        )


# Describes an order in the table.
class OperationsOrder(BaseModel):
    """An order as the control center shows it. The address is left out: not needed."""

    id: uuid.UUID
    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    status: OrderStatus
    payment_status: PaymentStatus
    dispatch_status: DispatchStatus
    rider_id: uuid.UUID | None
    delivery_location: Location
    paid_at: datetime | None
    acceptance_deadline: datetime | None = Field(
        description="Until when the restaurant must accept"
    )
    cancelled_at: datetime | None
    cancellation_reason: CancellationReason | None
    rejection_reason: RejectionReason | None
    refunded_at: datetime | None
    created_at: datetime
    updated_at: datetime

    # Translates a database row.
    @classmethod
    def from_order(cls, order: Order) -> Self:
        """Build the description of an order.

        Args:
            order: Loaded order.
        """
        return cls(
            id=order.id,
            customer_id=order.customer_id,
            restaurant_id=order.restaurant_id,
            status=order.current_status,
            payment_status=order.payment_status,
            dispatch_status=order.dispatch_status,
            rider_id=order.rider_id,
            delivery_location=Location(
                lat=order.delivery_latitude, lng=order.delivery_longitude
            ),
            paid_at=order.paid_at,
            acceptance_deadline=order.acceptance_deadline,
            cancelled_at=order.cancelled_at,
            cancellation_reason=order.cancellation_reason,
            rejection_reason=order.rejection_reason,
            refunded_at=order.refunded_at,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )


# Describes one page of the table.
class OperationsOrderListResponse(BaseModel):
    """Some orders of the visitor's own demonstration, newest first."""

    orders: list[OperationsOrder]
    next_cursor: str | None = Field(
        description="Send it as `cursor` to get the next page. Null on the last page."
    )


# Describes a change of an order's status.
class StatusChange(BaseModel):
    """A stored step in the life of an order."""

    status: OrderStatus
    changed_at: datetime

    # Translates a database row.
    @classmethod
    def from_history(cls, entry: OrderStatusHistory) -> Self:
        """Build the description of a step.

        Args:
            entry: Row of the history.
        """
        return cls(status=entry.new_status, changed_at=entry.changed_at)


# Describes how an order was announced to dispatch.
class EventTrace(BaseModel):
    """The event in the outbox."""

    created_at: datetime
    published_at: datetime | None = Field(description="When Redis had confirmed it")
    rejected_at: datetime | None
    attempts: int = Field(description="Attempts to publish that ended with a result")
    last_error: str | None = Field(description="Short reason of the latest failure")

    # Translates a database row.
    @classmethod
    def from_event(cls, event: OutboxEvent) -> Self:
        """Build the description of an event.

        Args:
            event: Row of the outbox.
        """
        return cls(
            created_at=event.created_at,
            published_at=event.published_at,
            rejected_at=event.rejected_at,
            attempts=event.attempt_count,
            last_error=event.last_error,
        )


# Describes the search for a rider.
class SearchTrace(BaseModel):
    """The dispatch job."""

    created_at: datetime
    offer_rounds: int = Field(description="How many times riders were asked")
    failures: int = Field(description="Technical failures in a row")
    next_step_at: datetime | None = Field(
        description="When a worker looks at it again, or null when it is over"
    )
    finished_at: datetime | None
    last_error: str | None

    # Translates a database row.
    @classmethod
    def from_job(cls, job: DispatchJob) -> Self:
        """Build the description of a search.

        Args:
            job: The dispatch job.
        """
        return cls(
            created_at=job.created_at,
            offer_rounds=job.offer_round,
            failures=job.failure_count,
            next_step_at=job.available_at if job.finished_at is None else None,
            finished_at=job.finished_at,
            last_error=job.last_error,
        )


# Describes a question to a rider.
class OfferTrace(BaseModel):
    """An offer and what became of it."""

    id: uuid.UUID
    rider_id: uuid.UUID
    status: OfferStatus = Field(
        description="An overdue offer stays PENDING until a worker closes it"
    )
    offered_at: datetime
    expires_at: datetime
    responded_at: datetime | None = Field(
        description="When the rider answered. No time is stored for CANCELLED."
    )

    # Translates a database row.
    @classmethod
    def from_offer(cls, offer: RiderOffer) -> Self:
        """Build the description of an offer.

        Args:
            offer: Loaded offer.
        """
        return cls(
            id=offer.id,
            rider_id=offer.rider_id,
            status=offer.status,
            offered_at=offer.offered_at,
            expires_at=offer.expires_at,
            responded_at=offer.responded_at,
        )


# Describes one step of a refund.
class RefundStep(BaseModel):
    """Something that happened to a refund."""

    type: RefundEventType
    occurred_at: datetime
    detail: str | None

    # Translates a database row.
    @classmethod
    def from_event(cls, event: RefundEvent) -> Self:
        """Build the description of a step.

        Args:
            event: Row of the history.
        """
        return cls(
            type=event.event_type, occurred_at=event.occurred_at, detail=event.detail
        )


# Describes how the money goes back.
class RefundTrace(BaseModel):
    """The refund of a cancelled order."""

    amount: float
    reason: CancellationReason
    requested_at: datetime
    failures: int = Field(description="Failed attempts in a row")
    next_attempt_at: datetime | None = Field(
        description="When a worker tries it again, or null if it is over"
    )
    refunded_at: datetime | None
    failed_at: datetime | None = Field(description="When the last attempt has failed")
    last_error: str | None
    steps: list[RefundStep] = Field(description="Oldest first")

    # Translates the database rows.
    @classmethod
    def from_refund(cls, refund: Refund, events: Sequence[RefundEvent]) -> Self:
        """Build the description of a refund.

        Args:
            refund: The refund.
            events: Its history.
        """
        is_over = refund.refunded_at is not None or refund.failed_at is not None
        return cls(
            amount=float(refund.amount),
            reason=refund.reason,
            requested_at=refund.created_at,
            failures=refund.failure_count,
            next_attempt_at=None if is_over else refund.available_at,
            refunded_at=refund.refunded_at,
            failed_at=refund.failed_at,
            last_error=refund.last_error,
            steps=[RefundStep.from_event(event) for event in events],
        )


# Describes one order in full.
class OrderTraceResponse(BaseModel):
    """An order with everything that is stored about its way."""

    order: OperationsOrder
    history: list[StatusChange] = Field(description="Oldest first")
    event: EventTrace | None = Field(description="Null before READY")
    search: SearchTrace | None = Field(
        description="Null until a dispatch worker has received the event"
    )
    offers: list[OfferTrace] = Field(description="Oldest first")
    refund: RefundTrace | None = Field(description="Null unless it was cancelled")

    # Translates the collected rows.
    @classmethod
    def from_trace(cls, trace: OrderTrace) -> Self:
        """Build the response.

        Args:
            trace: The order with its related rows.
        """
        return cls(
            order=OperationsOrder.from_order(trace.order),
            history=[StatusChange.from_history(e) for e in trace.order.status_history],
            event=EventTrace.from_event(trace.event) if trace.event else None,
            search=SearchTrace.from_job(trace.job) if trace.job else None,
            offers=[
                OfferTrace.from_offer(offer)
                for offer in sorted(
                    trace.order.offers, key=lambda offer: (offer.offered_at, offer.id)
                )
            ],
            refund=RefundTrace.from_refund(trace.refund, trace.refund_events)
            if trace.refund
            else None,
        )


# Describes something that happened.
class ActivityResponse(BaseModel):
    """An entry of the timeline."""

    id: str = Field(description="Never changes, and no other entry has it")
    kind: ActivityKind
    order_id: uuid.UUID
    occurred_at: datetime | None = Field(
        description="The stored time. Null for a cancelled offer, because nobody "
        "stores that time. For an expired offer, it is the deadline."
    )
    rider_id: uuid.UUID | None
    order_status: OrderStatus | None = Field(description="Only for STATUS_CHANGED")
    attempts: int | None = Field(
        description="Attempts to publish an event, or offer rounds of a finished search"
    )
    reason: str | None = Field(
        description="Why the order was cancelled, or why something has failed"
    )

    # Translates an entry.
    @classmethod
    def from_activity(cls, activity: Activity) -> Self:
        """Build the description of an entry.

        Args:
            activity: What happened.
        """
        return cls(
            id=f"{activity.kind}:{activity.position.source_id}",
            kind=activity.kind,
            order_id=activity.order_id,
            occurred_at=activity.occurred_at,
            rider_id=activity.rider_id,
            order_status=activity.order_status,
            attempts=activity.attempts,
            reason=activity.reason,
        )


# Describes one page of the timeline.
class ActivityListResponse(BaseModel):
    """Some entries of the timeline, newest first."""

    entries: list[ActivityResponse]
    next_cursor: str | None = Field(
        description="Send it as `cursor` to get the next page. Null on the last page."
    )
    max_orders: int = Field(
        default=MAX_ACTIVITY_ORDERS,
        description="The timeline covers only this many of the newest orders",
    )


# Describes how long something took.
class TimingResponse(BaseModel):
    """A stretch between two stored times. Without orders, the durations are null."""

    name: TimingName
    count: int = Field(description="Orders in which both times are known")
    shortest_ms: int | None
    median_ms: int | None
    longest_ms: int | None


# Describes how fast dispatch was.
class DispatchTimingsResponse(BaseModel):
    """Durations in the visitor's own demonstration, measured by PostgreSQL's clock.

    These are a few real orders, not a performance test. There are no percentiles,
    because they would be meaningless for so few values.
    """

    measured_at: datetime
    orders: int = Field(description="Orders that were looked at")
    max_orders: int = Field(description="Only this many of the newest are looked at")
    first_order_at: datetime | None = Field(
        description="When the oldest of them was placed"
    )
    timings: list[TimingResponse]

    # Translates the timings.
    @classmethod
    def from_timings(cls, timings: DispatchTimings) -> Self:
        """Build the response.

        Args:
            timings: The calculated durations.
        """
        return cls(
            measured_at=timings.measured_at,
            orders=timings.orders,
            max_orders=MAX_TIMED_ORDERS,
            first_order_at=timings.first_order_at,
            timings=[
                TimingResponse(
                    name=timing.name,
                    count=timing.count,
                    shortest_ms=timing.shortest_ms,
                    median_ms=timing.median_ms,
                    longest_ms=timing.longest_ms,
                )
                for timing in timings.timings
            ],
        )


# Calculates when a worker last succeeded.
def _find_last_success(instance: WorkerInstance) -> datetime | None:
    """Turn the age in a report into a time.

    Args:
        instance: A worker process.

    Returns:
        The time, or None if it is unknown or there was no success yet.
    """
    report = instance.report
    if report is None or report.last_success_age_ms is None:
        return None
    return instance.last_heartbeat_at - timedelta(
        milliseconds=report.last_success_age_ms
    )


# Describes one kind of worker to a visitor.
class WorkerSummary(BaseModel):
    """What a visitor may know about a worker: whether it works, and nothing more."""

    type: WorkerType
    state: WorkerState = Field(
        description="RUNNING, DEGRADED (runs with errors), STOPPED (said goodbye), "
        "SILENT (no report any more, for whatever reason), NOT_SEEN (none within a "
        "day) or UNKNOWN (Redis did not answer)"
    )
    running_instances: int | None = Field(
        description="Processes that report regularly, or null if nobody knows"
    )
    last_heartbeat_at: datetime | None
    last_success_at: datetime | None = Field(
        description="When a loop of the worker last finished a round without an error. "
        "A round counts even if there was nothing to do."
    )

    # Translates the state of a worker.
    @classmethod
    def from_status(cls, status: WorkerStatus) -> Self:
        """Build the summary of all processes of one kind.

        Args:
            status: State of the worker.
        """
        successes = [_find_last_success(instance) for instance in status.instances]
        return cls(
            type=status.type,
            state=status.state,
            running_instances=_count_running(status),
            last_heartbeat_at=status.instances[0].last_heartbeat_at
            if status.instances
            else None,
            last_success_at=max((time for time in successes if time), default=None),
        )


# Counts the processes that report.
def _count_running(status: WorkerStatus) -> int | None:
    """Return how many processes are running, or None if nobody knows.

    Args:
        status: State of the worker.
    """
    if status.state is WorkerState.UNKNOWN:
        return None
    return sum(
        judge_instance(instance) in (WorkerState.RUNNING, WorkerState.DEGRADED)
        for instance in status.instances
    )


# Describes all workers to a visitor.
class WorkersResponse(BaseModel):
    """The background workers. All demonstrations share them."""

    checked_at: datetime
    silent_after_seconds: float = Field(
        description="A worker without a report for this long counts as silent"
    )
    workers: list[WorkerSummary]

    # Translates the reading.
    @classmethod
    def from_reading(cls, reading: WorkerReading, silent_after_seconds: float) -> Self:
        """Build the response.

        Args:
            reading: State of all workers.
            silent_after_seconds: Configured lifetime of a report.
        """
        return cls(
            checked_at=reading.checked_at,
            silent_after_seconds=silent_after_seconds,
            workers=[WorkerSummary.from_status(status) for status in reading.workers],
        )


# Describes the request of an operator to sign in.
class OperatorSignInRequest(BaseModel):
    """What an operator must know."""

    # SecretStr keeps the code out of logs and error messages.
    access_code: SecretStr = Field(max_length=200)


# Confirms the sign-in of an operator.
class OperatorSessionResponse(BaseModel):
    """How long the operator stays signed in. The proof itself is only in the cookie."""

    expires_in_seconds: int


# Describes one worker process to an operator.
class WorkerInstanceResponse(BaseModel):
    """A process and its latest report."""

    id: str = Field(description="Random name. A restarted worker has a new one.")
    state: WorkerState
    last_heartbeat_at: datetime
    started_at: datetime | None = Field(description="Null if its report has expired")
    last_success_at: datetime | None
    problems: dict[str, str] = Field(
        description="Loop -> what is wrong with it. Never the text of an error."
    )
    recent_errors: int | None = Field(
        description="Failed rounds within the last minutes"
    )

    # Translates a process.
    @classmethod
    def from_instance(cls, instance: WorkerInstance) -> Self:
        """Build the description of a process.

        Args:
            instance: What Redis knows about it.
        """
        report = instance.report
        return cls(
            id=instance.id,
            state=judge_instance(instance),
            last_heartbeat_at=instance.last_heartbeat_at,
            started_at=instance.last_heartbeat_at
            - timedelta(milliseconds=report.uptime_ms)
            if report
            else None,
            last_success_at=_find_last_success(instance),
            problems=dict(report.problems) if report else {},
            recent_errors=report.recent_errors if report else None,
        )


# Describes one kind of worker to an operator.
class WorkerDetails(WorkerSummary):
    """A worker with its processes."""

    known_instances: int = Field(description="Processes of the last day")
    instances: list[WorkerInstanceResponse] = Field(
        description=f"The latest {MAX_LISTED_INSTANCES} of them"
    )

    # Translates the state of a worker.
    @classmethod
    def from_status(cls, status: WorkerStatus) -> Self:
        """Build the details of all processes of one kind.

        Args:
            status: State of the worker.
        """
        summary = WorkerSummary.from_status(status)
        return cls(
            **summary.model_dump(),
            known_instances=len(status.instances),
            instances=[
                WorkerInstanceResponse.from_instance(instance)
                for instance in status.instances[:MAX_LISTED_INSTANCES]
            ],
        )


# Describes the outbox.
class OutboxResponse(BaseModel):
    """Events in PostgreSQL that Redis has not confirmed yet."""

    waiting: int
    due: int = Field(
        description="Those that a publisher should take now. If this keeps growing, "
        "no publisher is working, or too few."
    )
    retrying: int = Field(description="Those with at least one failed attempt")
    oldest_age_seconds: float | None = Field(description="Null if nothing is waiting")

    # Translates the numbers.
    @classmethod
    def from_backlog(cls, backlog: OutboxBacklog) -> Self:
        """Build the response.

        Args:
            backlog: Numbers from PostgreSQL.
        """
        return cls(
            waiting=backlog.waiting,
            due=backlog.due,
            retrying=backlog.retrying,
            oldest_age_seconds=backlog.oldest_age_seconds,
        )


# Describes how often something went wrong.
class FailureReason(BaseModel):
    """A short reason, and the number of jobs that failed for it."""

    reason: str
    count: int


# Describes the searches for riders.
class JobsResponse(BaseModel):
    """Dispatch jobs that are not finished."""

    unfinished: int = Field(
        description="Most of them wait for a rider's answer, so this is no backlog"
    )
    due: int = Field(description="Those that a dispatch worker should take now")
    failing: int = Field(
        description="Those whose latest attempt had a technical failure"
    )
    failures: list[FailureReason] = Field(description="The most frequent reasons")

    # Translates the numbers.
    @classmethod
    def from_backlog(cls, backlog: JobBacklog) -> Self:
        """Build the response.

        Args:
            backlog: Numbers from PostgreSQL.
        """
        return cls(
            unfinished=backlog.unfinished,
            due=backlog.due,
            failing=backlog.failing,
            failures=[
                FailureReason(reason=reason, count=count)
                for reason, count in backlog.reasons
            ],
        )


# Describes the open questions to riders.
class OffersResponse(BaseModel):
    """Offers without an answer."""

    open: int = Field(description="Can still be accepted")
    overdue: int = Field(
        description="Their time is over, but no worker has closed them yet"
    )

    # Translates the numbers.
    @classmethod
    def from_backlog(cls, backlog: OfferBacklog) -> Self:
        """Build the response.

        Args:
            backlog: Numbers from PostgreSQL.
        """
        return cls(open=backlog.open, overdue=backlog.overdue)


# Describes the money that must go back to customers.
class RefundsResponse(BaseModel):
    """Refunds that are not done."""

    open: int = Field(description="A worker takes care of them")
    due: int = Field(description="Those that a worker should try now")
    retrying: int = Field(description="Open ones with at least one failed attempt")
    failed: int = Field(
        description="All attempts have failed. See app.commands.retry_refunds."
    )

    # Translates the numbers.
    @classmethod
    def from_backlog(cls, backlog: RefundBacklog) -> Self:
        """Build the response.

        Args:
            backlog: Numbers from PostgreSQL.
        """
        return cls(
            open=backlog.open,
            due=backlog.due,
            retrying=backlog.retrying,
            failed=backlog.failed,
        )


# Describes messages that need a person.
class RejectedMessagesResponse(BaseModel):
    """Messages that the dispatch workers could not use."""

    count: int = Field(description=f"Counted up to {MAX_REJECTED_COUNTED}")
    is_limit_reached: bool = Field(description="There may be more than were counted")
    latest_at: datetime | None

    # Translates the numbers.
    @classmethod
    def from_messages(cls, messages: RejectedMessages) -> Self:
        """Build the response.

        Args:
            messages: Numbers from PostgreSQL.
        """
        return cls(
            count=messages.count,
            is_limit_reached=messages.count >= MAX_REJECTED_COUNTED,
            latest_at=messages.latest_at,
        )


# Describes the stream.
class StreamResponse(BaseModel):
    """The Redis stream between publisher and dispatch workers."""

    entries: int = Field(
        description="All messages in the stream. Finished ones stay in it for a while, "
        "so a large number is normal."
    )
    undelivered: int | None = Field(
        description="Not received by any worker yet (consumer lag). Null if Redis "
        "cannot tell."
    )
    unconfirmed: int = Field(
        description="Received but not confirmed: in progress, or their worker crashed"
    )

    # Translates the numbers.
    @classmethod
    def from_state(cls, state: StreamState) -> Self:
        """Build the response.

        Args:
            state: Numbers from Redis.
        """
        return cls(
            entries=state.entries,
            undelivered=state.undelivered,
            unconfirmed=state.unconfirmed,
        )


# Describes the whole system to an operator.
class SystemResponse(BaseModel):
    """Workers and queues of everybody together.

    If a part is null, its server did not answer. That does not mean that nothing is
    waiting.
    """

    checked_at: datetime
    silent_after_seconds: float
    workers: list[WorkerDetails]
    outbox: OutboxResponse | None
    jobs: JobsResponse | None
    offers: OffersResponse | None
    refunds: RefundsResponse | None
    rejected_messages: RejectedMessagesResponse | None
    stream: StreamResponse | None

    # Translates both readings.
    @classmethod
    def from_readings(
        cls, workers: WorkerReading, queues: QueueReading, silent_after_seconds: float
    ) -> Self:
        """Build the response.

        Args:
            workers: State of all workers.
            queues: State of all queues.
            silent_after_seconds: Configured lifetime of a report.
        """
        database, stream = queues.database, queues.stream
        return cls(
            # The older of the two, so nothing looks more recent than it is.
            checked_at=min(workers.checked_at, queues.checked_at),
            silent_after_seconds=silent_after_seconds,
            workers=[WorkerDetails.from_status(status) for status in workers.workers],
            outbox=OutboxResponse.from_backlog(database.outbox) if database else None,
            jobs=JobsResponse.from_backlog(database.jobs) if database else None,
            offers=OffersResponse.from_backlog(database.offers) if database else None,
            refunds=RefundsResponse.from_backlog(database.refunds)
            if database
            else None,
            rejected_messages=RejectedMessagesResponse.from_messages(database.rejected)
            if database
            else None,
            stream=StreamResponse.from_state(stream) if stream else None,
        )
