"""Database operations on the lasting records of demo sessions."""

import uuid
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DemoSessionRecord

# A session that was neither ended nor reached its end. PostgreSQL's own clock decides,
# so all servers agree.
_IS_ACTIVE = (
    DemoSessionRecord.ended_at.is_(None),
    DemoSessionRecord.expires_at > func.clock_timestamp(),
)


# Knows which demonstrations are still running. It never commits: the service does.
class DemoScopeRepository:
    """Queries for ``demo_sessions``.

    ``DemoSessionRepository`` in Redis connects a cookie with a session. This one
    decides whether the session may still act.
    """

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Saves a new demonstration.
    async def add(self, record: DemoSessionRecord) -> None:
        """Insert a session. Do this first, because its actors refer to it.

        Args:
            record: Unsaved session.
        """
        self._session.add(record)
        await self._session.flush()

    # Finds running demonstrations.
    async def find_active(self, demo_session_ids: set[uuid.UUID]) -> set[uuid.UUID]:
        """Return those sessions that are still running, with a single query.

        Args:
            demo_session_ids: Sessions to check. Unknown ones count as ended.
        """
        result = await self._session.scalars(
            select(DemoSessionRecord.id).where(
                DemoSessionRecord.id.in_(demo_session_ids), *_IS_ACTIVE
            )
        )
        return set(result)

    # Keeps a demonstration from ending in the middle of a decision.
    async def lock_if_active(self, demo_session_id: uuid.UUID | None) -> bool:
        """Check a session and keep it as it is until the transaction ends.

        ``end`` waits for this lock. So once a session has ended, no transaction can
        still be creating an offer or an assignment for it. Several transactions can
        hold the lock at once (``FOR SHARE``), so riders do not wait for each other.

        This is always the last lock a transaction takes, and ``end`` takes no other
        one. Therefore it can never cause a deadlock.

        Args:
            demo_session_id: Session to check, or None for ordinary traffic, which
                needs neither a query nor a lock.

        Returns:
            Whether work for this scope may continue.
        """
        if demo_session_id is None:
            return True
        found = await self._session.scalar(
            select(DemoSessionRecord.id)
            .where(DemoSessionRecord.id == demo_session_id, *_IS_ACTIVE)
            .with_for_update(read=True)
        )
        return found is not None

    # Lets the orders of a demonstration be counted one after another.
    async def lock_for_counting(self, demo_session_id: uuid.UUID) -> bool:
        """Check a session, and make others who count wait until the transaction ends.

        ``lock_if_active`` is not enough for that, because several transactions can hold
        that lock at once. This one is for a single owner. It also waits for riders who
        are being assigned at this moment, and they wait for it, but only for the few
        milliseconds that a new order takes.

        It is ``FOR NO KEY UPDATE`` and not the stronger ``FOR UPDATE``. Every new order
        already holds a weak lock on its session, because of the foreign key. Two new
        orders would wait for each other forever if both asked for the strong one.

        Like ``lock_if_active``, this is always the last lock a transaction takes.

        Args:
            demo_session_id: Session whose orders will be counted.

        Returns:
            Whether the session is still running.
        """
        found = await self._session.scalar(
            select(DemoSessionRecord.id)
            .where(DemoSessionRecord.id == demo_session_id, *_IS_ACTIVE)
            .with_for_update(key_share=True)
        )
        return found is not None

    # Ends a demonstration for good.
    async def end(self, demo_session_id: uuid.UUID) -> datetime | None:
        """Mark a session as ended. The first call decides the time.

        Args:
            demo_session_id: Session to end.

        Returns:
            When it ended, or None if it had ended before.
        """
        return await self._session.scalar(
            update(DemoSessionRecord)
            .where(
                DemoSessionRecord.id == demo_session_id,
                DemoSessionRecord.ended_at.is_(None),
            )
            .values(ended_at=func.clock_timestamp())
            .returning(DemoSessionRecord.ended_at)
        )
