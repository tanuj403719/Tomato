"""Gives the money of cancelled orders back, exactly once.

The hard question is what to do after a lost answer: did the payment system give the
money back or not? Nobody can know, so the only safe way is to ask again with the same
idempotency key. The payment system then recognises the refund and repeats its answer.
"""

import asyncio
import logging
import time
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.retry import calculate_retry_delay
from app.repositories.orders import OrderRepository
from app.repositories.refunds import ClaimedRefund, RefundRepository
from app.services.tracking_notifier import TrackingNotifier

logger = logging.getLogger(__name__)


# Describes what we expect from a payment system.
class RefundProvider(Protocol):
    """Somebody who can send money back to a customer."""

    # Gives money back.
    async def refund(self, idempotency_key: str, amount: Decimal) -> str:
        """Return money to the customer who paid it.

        Calling it again with the same key must not move money again. It must return the
        same receipt.

        Args:
            idempotency_key: Names the refund. Every attempt uses the same one.
            amount: How much to give back.

        Returns:
            A receipt.

        Raises:
            Exception: If it is not certain that the money was given back.
        """
        ...


# Plays the part of a payment system.
class SimulatedRefundProvider:
    """Confirms every refund. No real money moves.

    It belongs to the simulated payments of this project, like ``demo_payments.py``. The
    receipt is made from the key, so repeating a call returns the same receipt. That is
    exactly what a real payment system promises.
    """

    # Confirms a refund.
    async def refund(self, idempotency_key: str, amount: Decimal) -> str:
        """Return a receipt for the refund.

        Args:
            idempotency_key: Names the refund.
            amount: How much to give back.
        """
        return f"simulated_refund_{idempotency_key}"


# Works through the refunds that are due.
class RefundService:
    """Handles every refund that is due: new, waiting for a retry, or abandoned.

    Each refund takes three separate steps:

    1. a transaction that claims it for this worker
    2. the request to the payment system, without any lock in PostgreSQL
    3. a transaction that records the answer

    A crash between 2 and 3 is the dangerous moment: the money is back, but we have not
    written it down. The claim then ends by itself, and the next worker repeats step 2
    with the same key. So the customer still gets the money only once.
    """

    # Stores the connections and limits.
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        provider: RefundProvider,
        notifier: TrackingNotifier,
        settings: Settings,
        worker_id: str,
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            provider: The payment system.
            notifier: Tells customers who are watching about the refund.
            settings: Settings with the ``refund_...`` values.
            worker_id: Name of this worker in the logs.
        """
        self._session_factory = session_factory
        self._provider = provider
        self._notifier = notifier
        self._settings = settings
        self._worker_id = worker_id
        self._timeout = settings.dispatch_operation_timeout_seconds

    # Handles the refunds that are due now.
    async def process_due_refunds(self, stop: asyncio.Event) -> bool:
        """Claim one batch of due refunds and try each of them once.

        Args:
            stop: Set when the worker should end. The current refund is finished, and
                the others are given back.

        Returns:
            Whether any refund was due.

        Raises:
            Exception: Any outage of PostgreSQL. The claims end by themselves, and the
                refunds are then due again.
        """
        token = uuid.uuid4()
        lease_seconds = self._settings.dispatch_claim_lease_seconds
        # Measured from before the claim, so it ends a little early, never late.
        lease_end = time.monotonic() + lease_seconds
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            refunds = await RefundRepository(session).claim(
                token,
                self._settings.dispatch_job_batch_size,
                timedelta(seconds=lease_seconds),
            )
        for index, refund in enumerate(refunds):
            # Asking and recording can each take the full time limit.
            if stop.is_set() or time.monotonic() + 2 * self._timeout > lease_end:
                await self._release(refunds[index:], token)
                break
            await self._process(refund, token)
        return bool(refunds)

    # Tries one refund.
    async def _process(self, claimed: ClaimedRefund, token: uuid.UUID) -> None:
        """Ask the payment system, and record its answer.

        Args:
            claimed: Refund that was claimed.
            token: Token it was claimed with.
        """
        if claimed.was_abandoned:
            logger.warning(
                "Abandoned refund is tried again", extra=self._details(claimed)
            )
        reference = None
        error = ""
        try:
            async with asyncio.timeout(self._timeout):
                reference = await self._provider.refund(str(claimed.id), claimed.amount)
        # Whatever went wrong, the money may or may not be back. Asking again is always
        # safe, and forgetting about it never is.
        except Exception as problem:  # noqa: BLE001
            # Only the type: the message may contain private data.
            error = type(problem).__name__
        if await self._record(claimed, token, reference, error):
            await self._notifier.order_changed(claimed.order_id)

    # Saves what the payment system has answered.
    async def _record(
        self,
        claimed: ClaimedRefund,
        token: uuid.UUID,
        reference: str | None,
        error: str,
    ) -> bool:
        """Record a success, a failure to be repeated, or the last failure.

        Args:
            claimed: Refund that was claimed.
            token: Token it was claimed with.
            reference: Receipt, or None after a failure.
            error: Type of the failure.

        Returns:
            Whether the customer can see a difference.
        """
        details = self._details(claimed)
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            refunds = RefundRepository(session)
            order = await OrderRepository(session).lock_order(claimed.order_id)
            refund = await refunds.lock_claimed(claimed.id, token)
            if order is None or refund is None:
                # We were too slow, and the claim has a new owner. They ask with the
                # same key and record the same answer.
                logger.warning("Claim was lost, result not recorded", extra=details)
                return False
            failures = refund.failure_count + 1
            is_last = failures >= self._settings.refund_max_attempts
            if reference is not None:
                await refunds.complete(order, refund, reference)
            elif is_last:
                await refunds.give_up(order, refund, error)
            else:
                delay = calculate_retry_delay(
                    failures,
                    self._settings.refund_retry_base_seconds,
                    self._settings.refund_retry_max_seconds,
                )
                await refunds.record_failure(refund, timedelta(seconds=delay), error)

        if reference is not None:
            logger.info("Refund completed", extra=details)
            return True
        details |= {"error_type": error, "failures": failures}
        if is_last:
            logger.error("Refund failed for good, needs a person", extra=details)
            return True
        logger.warning("Refund failed, trying again later", extra=details)
        return False

    # Gives back refunds that were not started.
    async def _release(self, refunds: list[ClaimedRefund], token: uuid.UUID) -> None:
        """Make refunds due again at once, for this worker or another one.

        Args:
            refunds: Refunds that were claimed.
            token: Token they were claimed with.
        """
        async with (
            asyncio.timeout(self._timeout),
            self._session_factory.begin() as session,
        ):
            await RefundRepository(session).release(
                [refund.id for refund in refunds], token
            )

    # Collects what is worth logging.
    def _details(self, refund: ClaimedRefund) -> dict[str, object]:
        """Describe a refund without private data.

        Args:
            refund: Refund that was claimed.
        """
        return {
            "worker": self._worker_id,
            "refund_id": str(refund.id),
            "order_id": str(refund.order_id),
        }
