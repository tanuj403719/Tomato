"""Rules for riders who accept an offer: the first valid acceptance wins.

Two things are limited, and each has its own row lock:

- an order can have one rider: everyone who changes it locks the order row
- a rider can carry a few orders: everyone who adds one locks the rider row

The locks are always taken in the same sequence as in the dispatch worker: order,
dispatch job, offers, rider, and at the end the demo session, if there is one. Two
transactions that took them the other way round could each wait for the other forever
(deadlock).
"""

import asyncio
import logging
import time
import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.retry import calculate_retry_delay
from app.core.security import Actor
from app.db.postgres import is_postgres_outage, is_transaction_conflict
from app.exceptions.base import ApplicationError
from app.exceptions.offers import (
    AcceptanceUnavailableError,
    OfferAccessDeniedError,
    OfferClosedError,
    OfferExpiredError,
    OfferNotFoundError,
    OrderAlreadyAssignedError,
    OrderNotDispatchableError,
    RiderCapacityFullError,
    RiderOfflineError,
    RiderUnavailableError,
)
from app.exceptions.orders import OrderNotPaidError
from app.exceptions.riders import RiderAccessDeniedError
from app.models import DispatchJob, Order, RiderOffer
from app.models.enums import OfferStatus, PaymentStatus, RiderAvailability
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.orders import OrderRepository
from app.repositories.rider_locations import RiderLocationRepository
from app.repositories.rider_offers import RiderOfferRepository
from app.repositories.riders import RiderRepository
from app.services.dispatch import needs_rider
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)

# How often one request tries, if only bad timing stops it.
MAX_ATTEMPTS = 3
# Pause before the next attempt; it doubles up to the maximum.
_RETRY_BASE_SECONDS = 0.05
_RETRY_MAX_SECONDS = 0.5


# Recognises a request that was already successful.
def is_accepted_before(order: Order, offer: RiderOffer) -> bool:
    """Check whether this offer won the order earlier.

    The status of the order does not matter: the answer stays the same after the
    food was picked up or delivered.

    Args:
        order: Order that was offered.
        offer: Offer of the rider who asks.

    Returns:
        True if the offer was accepted and its rider still has the order.
    """
    return offer.status is OfferStatus.ACCEPTED and order.rider_id == offer.rider_id


# Applies the rules that depend only on the order and the offer.
def check_open(order: Order, offer: RiderOffer, now: datetime) -> None:
    """Check that an offer can still win its order.

    Args:
        order: Order that was offered.
        offer: Offer the rider wants to accept.
        now: Current time of PostgreSQL.

    Raises:
        OrderAlreadyAssignedError: If the order has a rider.
        OfferExpiredError: If the deadline was reached, even if no worker has
            changed the status of the offer yet.
        OfferClosedError: If the offer ended in another way.
        OrderNotPaidError: If the order was never paid.
        OrderNotDispatchableError: If the order needs no rider in its state.
    """
    if order.rider_id is not None:
        raise OrderAlreadyAssignedError
    if offer.status is OfferStatus.EXPIRED:
        raise OfferExpiredError
    if offer.status is not OfferStatus.PENDING:
        raise OfferClosedError(offer.status)
    # The dispatch worker uses the same limit: at this moment, time is over.
    if offer.expires_at <= now:
        raise OfferExpiredError
    # PENDING, because a cancelled order was paid, but the money went back.
    if order.payment_status is PaymentStatus.PENDING:
        raise OrderNotPaidError
    if not needs_rider(order):
        raise OrderNotDispatchableError


# Turns one offer into an assignment.
class OfferAcceptanceService:
    """Assigns an order to the first rider who validly accepts it.

    Every attempt has three parts:

    1. a short read without locks, which also recognises repeated requests
    2. a look into Redis: is the rider online? Nothing is locked meanwhile
    3. one transaction that locks everything, checks everything and saves

    Only the third part decides. The first two find most problems early and
    cheaply, but what they saw may be outdated a moment later.
    """

    # Stores the connections and the time limit.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        locations: RiderLocationRepository,
        notifier: TrackingNotifier,
        timeout_seconds: float,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates a new session for each transaction, so no
                attempt can see rows that an earlier one has loaded.
            locations: Rider positions in Redis.
            notifier: Tells customers who are watching about the assignment.
            timeout_seconds: Longest time for one request.
        """
        self._session_factory = session_factory
        self._locations = locations
        self._notifier = notifier
        self._timeout = timeout_seconds

    # Handles one request from start to end.
    async def accept_offer(
        self, actor: Actor, rider_id: uuid.UUID, offer_id: uuid.UUID
    ) -> RiderOffer:
        """Give an order to a rider, or explain why that is impossible.

        Repeating a successful request returns the same result and changes
        nothing.

        Args:
            actor: The authenticated rider.
            rider_id: Rider from the URL.
            offer_id: Offer from the URL.

        Returns:
            The accepted offer.

        Raises:
            RiderAccessDeniedError: If the rider acts for someone else.
            ApplicationError: Any other reason from ``app/exceptions/offers.py``.
            redis.exceptions.RedisError: If nobody can say whether the rider is
                online. The offer stays open.
        """
        if actor.id != rider_id:
            raise RiderAccessDeniedError("You can only accept your own offers")

        details = {"rider_id": str(rider_id), "offer_id": str(offer_id)}
        try:
            # One limit for everything: waiting for locks, Redis and retries.
            async with asyncio.timeout(self._timeout):
                offer = await self._accept_with_retries(rider_id, offer_id, details)
        except ApplicationError as error:
            logger.info(
                "Acceptance rejected", extra=details | {"reason": type(error).__name__}
            )
            raise
        except Exception as error:
            # A TimeoutError counts as an outage as well. Mistakes in our code
            # and refused constraints do not: they must be noticed.
            if not is_postgres_outage(error):
                raise
            logger.warning(
                "Acceptance failed",
                extra=details | {"error_type": type(error).__name__},
            )
            raise AcceptanceUnavailableError from error
        # Outside the time limit: the assignment is committed, so nothing after it
        # may turn the answer into a failure.
        await self._notifier.order_changed(offer.order_id)
        return offer

    # Repeats attempts that failed only because of bad timing.
    async def _accept_with_retries(
        self, rider_id: uuid.UUID, offer_id: uuid.UUID, details: dict[str, str]
    ) -> RiderOffer:
        """Run complete attempts until one gives a definite answer.

        Args:
            rider_id: Rider who accepts.
            offer_id: Offer they accept.
            details: Values for the logs. The order ID is added when known.

        Returns:
            The accepted offer.

        Raises:
            AcceptanceUnavailableError: If the last attempt had bad timing too.
            Exception: Any other error, at once.
        """
        attempt = 1
        while True:
            try:
                return await self._attempt(rider_id, offer_id, details)
            except Exception as error:
                is_temporary = isinstance(
                    error, AcceptanceUnavailableError
                ) or is_transaction_conflict(error)
                if not is_temporary or attempt == MAX_ATTEMPTS:
                    raise
                logger.warning(
                    "Acceptance retried",
                    extra=details
                    | {"attempt": attempt, "error_type": type(error).__name__},
                )
            # PostgreSQL has undone the whole transaction and released its locks,
            # so nothing is held during this pause.
            await asyncio.sleep(
                calculate_retry_delay(attempt, _RETRY_BASE_SECONDS, _RETRY_MAX_SECONDS)
            )
            attempt += 1

    # Performs the three parts once.
    async def _attempt(
        self, rider_id: uuid.UUID, offer_id: uuid.UUID, details: dict[str, str]
    ) -> RiderOffer:
        """Look at the offer, look at the rider, then decide under locks.

        Args:
            rider_id: Rider who accepts.
            offer_id: Offer they accept.
            details: Values for the logs. The order ID is added here.

        Returns:
            The accepted offer.
        """
        async with self._session_factory.begin() as session:
            offer = await RiderOfferRepository(session).find_offer(offer_id)
            if offer is None:
                raise OfferNotFoundError
            # From here on, the rider is known to exist: the offer belongs to
            # them, and its rider_id is a foreign key.
            if offer.rider_id != rider_id:
                raise OfferAccessDeniedError
            details["order_id"] = str(offer.order_id)
            # First of all rules. A repeated request must succeed even if the
            # rider is offline or full by now, or the deadline has passed.
            if is_accepted_before(offer.order, offer):
                logger.info("Acceptance repeated", extra=details)
                return offer
            now = await DispatchJobRepository(session).current_time()
            # None of these reasons can disappear again, so stop early. This
            # spares most losers the locks and the question to Redis.
            check_open(offer.order, offer, now)

        # The transaction is over: nothing waits while we ask Redis.
        online_until = await self._find_online_deadline(
            rider_id, offer.order.demo_session_id
        )
        return await self._assign(offer.order_id, rider_id, offer_id, online_until)

    # Asks Redis whether the rider is there.
    async def _find_online_deadline(
        self, rider_id: uuid.UUID, demo_session_id: uuid.UUID | None
    ) -> float:
        """Return until when we may consider the rider online.

        Args:
            rider_id: Rider who accepts.
            demo_session_id: Demonstration of the order, or None. A rider of another
                scope is not found there and therefore counts as offline.

        Returns:
            A value of ``time.monotonic()``. It ends when the last location of
            the rider becomes too old.

        Raises:
            RiderOfflineError: If the last location is too old already, or if
                there is none.
        """
        # Read before the question, so the result is a little early, never late.
        asked_at = time.monotonic()
        position = await self._locations.for_scope(demo_session_id).find(rider_id)
        if position is None or not position.is_online:
            raise RiderOfflineError
        return asked_at + position.online_for_seconds

    # Decides and saves, all in one transaction.
    async def _assign(
        self,
        order_id: uuid.UUID,
        rider_id: uuid.UUID,
        offer_id: uuid.UUID,
        online_until: float,
    ) -> RiderOffer:
        """Assign the order if every rule holds while its rows are locked.

        If two riders accept the same order, the second one waits at the first
        lock. When it gets the lock, it reads the order as the winner left it
        and is rejected. Any exception undoes all changes and frees all locks.

        Args:
            order_id: Order that was offered.
            rider_id: Rider who accepts.
            offer_id: Offer they accept.
            online_until: End of the time in which the rider counts as online.

        Returns:
            The accepted offer.

        Raises:
            AcceptanceUnavailableError: If waiting took so long that Redis must
                be asked again.
        """
        async with self._session_factory.begin() as session:
            orders, jobs = OrderRepository(session), DispatchJobRepository(session)
            offers, riders = RiderOfferRepository(session), RiderRepository(session)

            # Never change this sequence. Each line may wait for another
            # transaction and then reads the latest committed state.
            order = await orders.lock_order(order_id)
            job = await jobs.lock_order_job(order_id)
            locked_offers = await offers.lock_offers(order_id, offer_id)
            rider = await riders.lock_rider(rider_id)

            # Orders, offers and riders are never deleted, and foreign keys
            # connect them, so rows that were found before still exist.
            assert order is not None and rider is not None
            [offer] = [row for row in locked_offers if row.id == offer_id]

            # Another copy of this request may have won while this one waited.
            if is_accepted_before(order, offer):
                logger.info("Acceptance repeated", extra=self._details(offer))
                return offer

            # Read after the last lock. The start of the transaction would be too
            # early, and waiting does not extend an offer.
            now = await jobs.current_time()
            check_open(order, offer, now)
            if job is None or job.finished_at is not None:
                raise OrderNotDispatchableError
            # Offers are only made within one demonstration. This is the last line of
            # defence, should an offer ever exist that must not.
            if rider.demo_session_id != order.demo_session_id:
                raise OfferAccessDeniedError
            if not await DemoScopeRepository(session).lock_if_active(
                order.demo_session_id
            ):
                raise OrderNotDispatchableError
            if rider.availability_status is RiderAvailability.BUSY:
                raise RiderUnavailableError
            # A separate query after the lock on the rider. It therefore sees
            # orders that another transaction assigned while this one waited, and
            # nobody can add another one until this transaction ends.
            if rider_id not in await riders.find_free_capacity(
                [rider_id], order.demo_session_id
            ):
                raise RiderCapacityFullError
            if time.monotonic() > online_until:
                raise AcceptanceUnavailableError

            competitors = [row for row in locked_offers if row.id != offer_id]
            await offers.accept(offer, now)
            await orders.assign_rider(order, rider_id)
            await offers.close(competitors, now)
            # Also removes the claim of a worker that is searching right now. It
            # will notice that and create no further offers.
            await jobs.finish(job)

        # After the block, so only once PostgreSQL has really committed.
        self._log_assignment(job, offer, competitors)
        return offer

    # Reports a completed assignment.
    def _log_assignment(
        self, job: DispatchJob, offer: RiderOffer, competitors: list[RiderOffer]
    ) -> None:
        """Log who won and what ended with it.

        Args:
            job: Finished dispatch job.
            offer: Accepted offer.
            competitors: Offers of other riders that were closed.
        """
        details = self._details(offer) | {"job_id": str(job.id)}
        logger.info("Rider assigned", extra=details)
        if competitors:
            closed = ",".join(str(row.id) for row in competitors)
            logger.info(
                "Competing offers closed", extra=details | {"closed_offer_ids": closed}
            )
        logger.info("Dispatch job finished", extra=details)

    # Collects the IDs for a log line.
    @staticmethod
    def _details(offer: RiderOffer) -> dict[str, str]:
        """Return the values that identify an acceptance in the logs.

        Args:
            offer: Offer of the rider.
        """
        return {
            "order_id": str(offer.order_id),
            "rider_id": str(offer.rider_id),
            "offer_id": str(offer.id),
        }
