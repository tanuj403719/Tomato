"""Rules for offering orders to nearby riders until someone accepts.

Nothing here assigns a rider. An offer is only a question.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.retry import calculate_retry_delay
from app.db.postgres import is_postgres_outage
from app.exceptions.dispatch import RedisUnavailableError
from app.models import DispatchJob, Order, Restaurant, RiderOffer
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.dispatch_jobs import ClaimedJob, DispatchJobRepository
from app.repositories.orders import OrderRepository
from app.repositories.rider_offers import RiderOfferRepository
from app.repositories.riders import RiderRepository
from app.services.rider_locations import RiderLocationService
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Decides whether an order still needs a rider.
def needs_rider(order: Order) -> bool:
    """Check the state of a locked order.

    Args:
        order: Order that has a dispatch job.

    Returns:
        False if the order was assigned, cancelled or delivered, or if its
        dispatch was ended in another way.
    """
    return (
        order.current_status is OrderStatus.READY
        and order.payment_status is PaymentStatus.SUCCEEDED
        and order.rider_id is None
        and order.dispatch_status
        in (DispatchStatus.SEARCHING, DispatchStatus.OFFER_PENDING)
    )


# Stops the search for a demonstration that is over.
async def end_demo_dispatch(
    jobs: DispatchJobRepository, order: Order, job: DispatchJob
) -> None:
    """Finish a job for good, without inventing anything about the order.

    Nobody can act in this demonstration any more, so further attempts would go on
    forever without result. ``dispatch_status`` becomes FAILED, which is true: the
    search has ended without a rider. ``current_status`` stays READY, because the food
    was neither delivered nor was the order cancelled.

    Args:
        jobs: Job queries of the current transaction.
        order: Order that was locked before.
        job: Its job, also locked.
    """
    order.dispatch_status = DispatchStatus.FAILED
    await jobs.finish(job, "Demo session ended")


# Describes what to search for.
@dataclass(frozen=True)
class SearchPlan:
    """Everything a search needs, without a database transaction.

    Attributes:
        latitude: Restaurant's latitude.
        longitude: Restaurant's longitude.
        asked: Riders who had an offer for this order before.
        rested: Those of them who may be asked again.
        demo_session_id: Demonstration the order belongs to, or None. Only riders of
            the same demonstration are searched.
    """

    latitude: float
    longitude: float
    asked: frozenset[uuid.UUID]
    rested: frozenset[uuid.UUID]
    demo_session_id: uuid.UUID | None


# Moves dispatch jobs forward, together with other workers.
class DispatchService:
    """Handles every job that is due: new, expired, waiting or abandoned.

    Each job takes three separate steps, so that no row stays locked while Redis
    is searching:

    1. a transaction that expires old offers and decides whether to search
    2. the search
    3. a transaction that checks everything again and saves new offers
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        create_locations: Callable[[AsyncSession], RiderLocationService],
        notifier: TrackingNotifier,
        settings: Settings,
        worker_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            create_locations: Builds the service that finds nearby riders.
            notifier: Tells customers who are watching about the search.
            settings: Settings with the ``dispatch_...`` values.
            worker_id: Name of this worker in the logs.
        """
        self._session_factory = session_factory
        self._create_locations = create_locations
        self._notifier = notifier
        self._settings = settings
        self._worker_id = worker_id
        self._timeout = settings.dispatch_operation_timeout_seconds

    # Handles the jobs that are due now.
    async def process_due_jobs(self, stop: asyncio.Event) -> bool:
        """Claim one batch of due jobs and take the next step for each.

        Args:
            stop: Set when the worker should end. The current job is finished,
                and the others are given back.

        Returns:
            Whether any job was due.

        Raises:
            RedisUnavailableError: If a search failed because of Redis. The other
                jobs were given back.
            Exception: Any outage of PostgreSQL. Claimed jobs are given back if
                possible. Otherwise they become due when their claims end.
        """
        token = uuid.uuid4()
        lease_seconds = self._settings.dispatch_claim_lease_seconds
        # Measured from before the claim, so it ends a little early, never late.
        lease_end = time.monotonic() + lease_seconds
        async with self._transaction() as session:
            jobs = await DispatchJobRepository(session).claim(
                token,
                self._settings.dispatch_job_batch_size,
                timedelta(seconds=lease_seconds),
            )
        if not jobs:
            return False
        for job in jobs:
            if job.was_abandoned:
                logger.warning("Expired claim recovered", extra=self._details(job))

        redis_error = None
        remaining = list(jobs)
        try:
            while (
                remaining
                and redis_error is None
                and not stop.is_set()
                # A job has three steps, each with its own time limit.
                and time.monotonic() + 3 * self._timeout <= lease_end
            ):
                job = remaining[0]
                try:
                    await self._process(job, token)
                    # Once per job, after its last transaction. If nothing changed,
                    # whoever looks finds nothing new.
                    await self._notifier.order_changed(job.order_id)
                except RedisUnavailableError as error:
                    # The other searches would fail too, each after a time limit.
                    redis_error = error
                # Only now, so that a job which PostgreSQL interrupts is still in here.
                remaining.pop(0)
        except Exception:
            await self._try_release(remaining, token)
            raise

        if remaining:
            await self._release(remaining, token)
        if redis_error is not None:
            raise redis_error
        return True

    # Gives back jobs that are not finished.
    async def _release(self, jobs: Sequence[ClaimedJob], token: uuid.UUID) -> None:
        """Make jobs due again at once, for this worker or another one.

        Args:
            jobs: Jobs that were claimed.
            token: Token they were claimed with.
        """
        async with self._transaction() as session:
            await DispatchJobRepository(session).release(
                [job.id for job in jobs], token
            )
        logger.info(
            "Jobs released", extra={"worker": self._worker_id, "jobs": len(jobs)}
        )

    # Gives jobs back after PostgreSQL has failed.
    async def _try_release(self, jobs: Sequence[ClaimedJob], token: uuid.UUID) -> None:
        """Try once to give jobs back, although PostgreSQL has just failed.

        Often it was only slow for a moment. The customer then waits one second for the
        next attempt, and not half a minute for the end of the claim. If this fails too,
        nothing is lost: the claim ends by itself.

        It is safe even if the failed transaction was saved after all. The job then no
        longer has our token, and jobs with another token are never changed.

        Args:
            jobs: Jobs that were claimed and not finished.
            token: Token they were claimed with.
        """
        try:
            await self._release(jobs, token)
        except Exception as error:  # noqa: BLE001 - the first error is the one that counts
            logger.warning(
                "Jobs not released, waiting for the end of the claim",
                extra={
                    "worker": self._worker_id,
                    "jobs": len(jobs),
                    "error_type": type(error).__name__,
                },
            )

    # Takes the next step for one job.
    async def _process(self, job: ClaimedJob, token: uuid.UUID) -> None:
        """Expire old offers, search, and offer the order to riders.

        Args:
            job: Job that was claimed.
            token: Token it was claimed with.

        Raises:
            RedisUnavailableError: If the search failed because of Redis.
            Exception: Any outage of PostgreSQL.
        """
        try:
            plan = await self._prepare(job, token)
            if plan is None:
                return
            started_at = time.monotonic()
            rider_ids = await self._find_riders(plan)
            duration_ms = round((time.monotonic() - started_at) * 1000, 1)
            logger.info(
                "Nearby search completed",
                extra=self._details(job)
                | {"riders": len(rider_ids), "duration_ms": duration_ms},
            )
            await self._save_offers(job, token, rider_ids)
        except Exception as error:
            if is_postgres_outage(error):
                raise
            # The failure is stored, so a job that always fails is tried less and
            # less often and does not keep others waiting.
            is_redis_error = isinstance(error, RedisUnavailableError)
            if not is_redis_error:
                logger.exception(
                    "Dispatch failed unexpectedly", extra=self._details(job)
                )
            await self._record_failure(
                job, token, str(error) if is_redis_error else type(error).__name__
            )
            if is_redis_error:
                raise

    # First step: look at the current state.
    async def _prepare(self, job: ClaimedJob, token: uuid.UUID) -> SearchPlan | None:
        """Expire overdue offers and decide whether a search is needed.

        Args:
            job: Job that was claimed.
            token: Token it was claimed with.

        Returns:
            What to search for, or None if there is nothing to search. The claim
            has ended in that case.
        """
        plan = None
        expired: Sequence[RiderOffer] = []
        is_finished = False
        async with self._transaction() as session:
            jobs, offers = DispatchJobRepository(session), RiderOfferRepository(session)
            order, row = await self._lock(session, job, token)
            if row is None:
                return None
            now = await jobs.current_time()
            expired = await offers.expire_overdue(order.id, now)
            deadline = await offers.find_pending_deadline(order.id)
            if not needs_rider(order):
                await jobs.finish(row)
                is_finished = True
            elif deadline is not None:
                # Riders can still accept. Never start a second round beside them.
                order.dispatch_status = DispatchStatus.OFFER_PENDING
                await jobs.schedule(row, deadline)
            elif not await DemoScopeRepository(session).lock_if_active(
                order.demo_session_id
            ):
                await end_demo_dispatch(jobs, order, row)
                is_finished = True
            else:
                order.dispatch_status = DispatchStatus.SEARCHING
                plan = await self._make_plan(session, order, now)

        # Logged after the block, so only once the changes are really committed.
        for offer in expired:
            logger.info(
                "Rider offer expired",
                extra=self._details(job)
                | {"offer_id": str(offer.id), "rider_id": str(offer.rider_id)},
            )
        if is_finished:
            logger.info("Dispatch job finished", extra=self._details(job))
        return plan

    # Collects what the search needs to know.
    async def _make_plan(
        self, session: AsyncSession, order: Order, now: datetime
    ) -> SearchPlan:
        """Load the pickup point and the riders who were asked before.

        Args:
            session: Session of the current transaction.
            order: Order that needs a rider.
            now: Current time of PostgreSQL.

        Returns:
            The plan.
        """
        restaurant = await session.get_one(Restaurant, order.restaurant_id)
        asked = await RiderOfferRepository(session).find_asked_riders(order.id)
        cooldown = timedelta(seconds=self._settings.dispatch_rider_cooldown_seconds)
        return SearchPlan(
            latitude=restaurant.latitude,
            longitude=restaurant.longitude,
            asked=frozenset(asked),
            rested=frozenset(
                rider_id
                for rider_id, ended_at in asked.items()
                if ended_at + cooldown <= now
            ),
            demo_session_id=order.demo_session_id,
        )

    # Second step: find riders. No transaction is open and nothing is locked.
    async def _find_riders(self, plan: SearchPlan) -> list[uuid.UUID]:
        """Choose the riders for the next round, nearest first.

        Riders who were never asked come first, even if they are farther away.
        Only if they do not fill the round, riders who did not accept earlier are
        asked again after a pause.

        Args:
            plan: What to search for.

        Returns:
            At most as many riders as one round may have. Empty if there are none.

        Raises:
            RedisUnavailableError: If Redis failed. This is not the same as an
                empty result.
        """
        wanted = self._settings.dispatch_offer_batch_size
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._session_factory() as session,
            ):
                locations = self._create_locations(session)
                riders = await locations.find_nearby_riders(
                    plan.latitude,
                    plan.longitude,
                    limit=wanted,
                    excluded=plan.asked,
                    demo_session_id=plan.demo_session_id,
                )
                if len(riders) < wanted and plan.rested:
                    chosen = {rider.rider_id for rider in riders}
                    riders += await locations.find_nearby_riders(
                        plan.latitude,
                        plan.longitude,
                        limit=wanted - len(riders),
                        excluded=(plan.asked - plan.rested) | chosen,
                        demo_session_id=plan.demo_session_id,
                    )
        # If PostgreSQL caused the timeout, the next transaction will show it.
        except (RedisError, TimeoutError) as error:
            raise RedisUnavailableError(type(error).__name__) from error
        return [rider.rider_id for rider in riders]

    # Third step: save the result.
    async def _save_offers(
        self, job: ClaimedJob, token: uuid.UUID, rider_ids: Sequence[uuid.UUID]
    ) -> None:
        """Create one round of offers, or plan the next search.

        The search took time, so everything is checked again under the locks.
        Offers, dispatch status and the next step are saved together or not at
        all.

        Args:
            job: Job that was claimed.
            token: Token it was claimed with.
            rider_ids: Riders to ask. Empty if nobody was found.
        """
        ttl = timedelta(seconds=self._settings.dispatch_offer_ttl_seconds)
        async with self._transaction() as session:
            jobs, offers = DispatchJobRepository(session), RiderOfferRepository(session)
            order, row = await self._lock(session, job, token)
            if row is None:
                return
            deadline = await offers.find_pending_deadline(order.id)
            # Read after waiting for the locks, so riders get their full time.
            now = await jobs.current_time()
            created: list[RiderOffer] = []
            if not needs_rider(order):
                await jobs.finish(row)
                message, extra = "Dispatch job finished", {}
            elif deadline is not None:
                await jobs.schedule(row, deadline)
                message, extra = "Offers exist already", {}
            elif not await DemoScopeRepository(session).lock_if_active(
                order.demo_session_id
            ):
                await end_demo_dispatch(jobs, order, row)
                message, extra = "Dispatch job finished", {}
            elif suitable := await self._keep_suitable(session, order, rider_ids):
                created = await offers.add_offers(order.id, suitable, now, now + ttl)
                order.dispatch_status = DispatchStatus.OFFER_PENDING
                row.offer_round += 1
                await jobs.schedule(row, now + ttl)
                message, extra = (
                    "Rider offers created",
                    {
                        "round": row.offer_round,
                        "offer_ids": ",".join(str(offer.id) for offer in created),
                        "rider_ids": ",".join(str(offer.rider_id) for offer in created),
                        "expires_at": (now + ttl).isoformat(),
                    },
                )
            else:
                # Always about the same delay. Finding nobody is normal, and a
                # rider may come online at any moment.
                base = self._settings.dispatch_no_rider_retry_seconds
                delay = calculate_retry_delay(1, base, base)
                await jobs.schedule(row, now + timedelta(seconds=delay))
                message, extra = (
                    "No rider found, retry scheduled",
                    {"retry_in_seconds": round(delay, 2)},
                )
        logger.info(message, extra=self._details(job) | extra)

    # Checks the result of the search against PostgreSQL.
    @staticmethod
    async def _keep_suitable(
        session: AsyncSession, order: Order, rider_ids: Sequence[uuid.UUID]
    ) -> list[uuid.UUID]:
        """Drop riders who must not or cannot take the order.

        Redis only suggests riders. Here, PostgreSQL decides: the rider must have the
        same scope as the order and a free place. So even a wrong entry in Redis can
        never bring an order to a rider of another demonstration.

        The riders are not locked. Whether there is still room is decided for good when
        one of them accepts.

        Args:
            session: Session of the current transaction.
            order: Order that was locked before.
            rider_ids: Riders the search has found, nearest first.

        Returns:
            Those who may be asked, in the same sequence.
        """
        if not rider_ids:
            return []
        free = await RiderRepository(session).find_free_capacity(
            rider_ids, order.demo_session_id
        )
        return [rider_id for rider_id in rider_ids if rider_id in free]

    # Plans another attempt after a technical problem.
    async def _record_failure(
        self, job: ClaimedJob, token: uuid.UUID, error: str
    ) -> None:
        """Store a failure and when to try again.

        Args:
            job: Job that was claimed.
            token: Token it was claimed with.
            error: Short reason without private data.
        """
        async with self._transaction() as session:
            jobs = DispatchJobRepository(session)
            _, row = await self._lock(session, job, token)
            if row is None:
                return
            delay = calculate_retry_delay(
                row.failure_count + 1,
                self._settings.dispatch_retry_base_seconds,
                self._settings.dispatch_retry_max_seconds,
            )
            now = await jobs.current_time()
            await jobs.record_failure(row, now + timedelta(seconds=delay), error)
        logger.warning(
            "Dispatch retry scheduled",
            extra=self._details(job)
            | {"error_type": error, "retry_in_seconds": round(delay, 2)},
        )

    # Locks what one job needs, always in the same order.
    async def _lock(
        self, session: AsyncSession, job: ClaimedJob, token: uuid.UUID
    ) -> tuple[Order, DispatchJob | None]:
        """Lock the order, then the job, and check who owns the job.

        Args:
            session: Session of the current transaction.
            job: Job that was claimed.
            token: Token it was claimed with.

        Returns:
            The order, and the job or None if another worker has claimed it. The
            caller must not change anything in that case.
        """
        order = await OrderRepository(session).lock_order(job.order_id)
        # The foreign key of the job guarantees that the order exists.
        assert order is not None
        row = await DispatchJobRepository(session).lock_claimed_job(job.id, token)
        if row is None:
            logger.warning("Claim lost, result not recorded", extra=self._details(job))
        return order, row

    # Opens one short transaction.
    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        """Provide a session whose changes are committed at the end.

        Yields:
            A session with a transaction.

        Raises:
            TimeoutError: If the transaction took too long.
        """
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            yield session

    # Collects the IDs for a log line.
    def _details(self, job: ClaimedJob) -> dict[str, object]:
        """Return the values that identify a job in the logs.

        Args:
            job: Job to describe.
        """
        return {
            "worker": self._worker_id,
            "job_id": str(job.id),
            "order_id": str(job.order_id),
        }
