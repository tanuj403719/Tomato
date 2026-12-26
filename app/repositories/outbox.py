"""Database operations on outbox events that wait to be published.

An event is in exactly one of these states:

- waiting: ``available_at`` is in the past, or in the future before a retry
- claimed: ``claim_token`` names the owner until ``available_at``
- published: ``published_at`` is set
- rejected: ``rejected_at`` is set, and a person has to look at it

All times come from the clock of PostgreSQL, so publishers on several computers
agree about when a claim ends.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import OutboxEvent


# Describes an event that a publisher may work on.
@dataclass(frozen=True)
class ClaimedEvent:
    """A copy of an event, usable after its transaction has ended.

    Attributes:
        id: ID of the event.
        order_id: Order it is about.
        event_type: What happened.
        payload: Details as stored, not validated.
        created_at: When it was created.
        attempt_count: How many attempts to send it have finished before.
        was_abandoned: Whether an earlier owner claimed it and never finished.
    """

    id: uuid.UUID
    order_id: uuid.UUID
    event_type: str
    payload: Any
    created_at: datetime
    attempt_count: int
    was_abandoned: bool


# Claims events and records what became of them. The service commits.
class OutboxRepository:
    """Queries for publishing outbox events."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Reserves events for one publisher.
    async def claim(
        self, token: uuid.UUID, limit: int, lease: timedelta
    ) -> list[ClaimedEvent]:
        """Claim the events that have been available for the longest time.

        ``FOR UPDATE SKIP LOCKED`` passes over rows that another publisher is
        claiming at this moment, instead of waiting for them. Those locks end
        with the transaction, so the token and the new ``available_at`` protect
        the events from then on.

        Events with an expired claim are found like all others, because their
        ``available_at`` has passed.

        Args:
            token: New random ID of this claim.
            limit: Most events to claim.
            lease: How long they are reserved.

        Returns:
            The claimed events. Empty if there is nothing to do.
        """
        rows = (
            await self._session.execute(
                select(
                    OutboxEvent.id,
                    OutboxEvent.order_id,
                    OutboxEvent.event_type,
                    OutboxEvent.payload,
                    OutboxEvent.created_at,
                    OutboxEvent.attempt_count,
                    OutboxEvent.claim_token.is_not(None).label("was_abandoned"),
                )
                # The first two conditions are those of the partial index.
                .where(
                    OutboxEvent.published_at.is_(None),
                    OutboxEvent.rejected_at.is_(None),
                    OutboxEvent.available_at <= func.now(),
                )
                .order_by(OutboxEvent.available_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if rows:
            await self._session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.id.in_([row.id for row in rows]))
                .values(claim_token=token, available_at=func.now() + lease)
            )
        return [ClaimedEvent(**row._mapping) for row in rows]

    # Records that Redis has the event.
    async def mark_published(self, event_id: uuid.UUID, token: uuid.UUID) -> bool:
        """Finish an event successfully.

        Args:
            event_id: Event that was sent.
            token: Token it was claimed with.

        Returns:
            False if another publisher has claimed it since. Nothing is changed
            in that case.
        """
        return await self._finish_claim(
            event_id,
            token,
            published_at=func.now(),
            attempt_count=OutboxEvent.attempt_count + 1,
            last_error=None,
        )

    # Records that sending failed, and when to try again.
    async def schedule_retry(
        self, event_id: uuid.UUID, token: uuid.UUID, delay: timedelta, error: str
    ) -> bool:
        """Give an event back after a failed attempt.

        Args:
            event_id: Event that was not sent.
            token: Token it was claimed with.
            delay: How long nobody should try again.
            error: Short reason without private data.

        Returns:
            False if another publisher has claimed it since.
        """
        return await self._finish_claim(
            event_id,
            token,
            available_at=func.now() + delay,
            attempt_count=OutboxEvent.attempt_count + 1,
            last_error=error,
        )

    # Sets aside an event that cannot be published.
    async def reject(self, event_id: uuid.UUID, token: uuid.UUID, error: str) -> bool:
        """Keep an invalid event, but stop trying to send it.

        Args:
            event_id: Event that is invalid.
            token: Token it was claimed with.
            error: Short reason without private data.

        Returns:
            False if another publisher has claimed it since.
        """
        return await self._finish_claim(
            event_id, token, rejected_at=func.now(), last_error=error
        )

    # Gives back events that were claimed but not tried.
    async def release(self, event_ids: Sequence[uuid.UUID], token: uuid.UUID) -> None:
        """Make events available again at once, without counting an attempt.

        Args:
            event_ids: Events to give back.
            token: Token they were claimed with. Events that have a new owner
                are left alone.
        """
        await self._session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id.in_(event_ids), OutboxEvent.claim_token == token)
            .values(claim_token=None, available_at=func.now())
        )

    # Ends a claim, but only for its owner.
    async def _finish_claim(
        self, event_id: uuid.UUID, token: uuid.UUID, **values: Any
    ) -> bool:
        """Update an event if the claim is still the current one.

        Comparing the token inside the UPDATE leaves no gap between checking and
        writing. If a new owner is claiming the event at this moment, PostgreSQL
        waits for that transaction and then compares again.

        A claim that has expired but was not taken over is accepted: the result
        is true and nobody else is working on the event.

        Args:
            event_id: Event to change.
            token: Token it was claimed with.
            **values: Column values that describe the result.

        Returns:
            Whether the event was changed.
        """
        updated_id = await self._session.scalar(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.claim_token == token)
            .values(claim_token=None, **values)
            .returning(OutboxEvent.id)
        )
        return updated_id is not None
