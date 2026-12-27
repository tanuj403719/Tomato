"""Rules for removing old demonstrations from PostgreSQL."""

import logging
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.postgres import read_only_transaction
from app.repositories.demo_cleanup import DemoCleanupRepository

logger = logging.getLogger(__name__)


# Describes what a cleanup did, or would do.
@dataclass(frozen=True)
class CleanupResult:
    """Outcome of one run.

    Attributes:
        records: Number of records for each table.
        waiting: Old sessions that a background worker has not finished yet.
        refused: Sessions that were kept because other records point to them.
    """

    records: Mapping[str, int]
    waiting: int
    refused: list[uuid.UUID] = field(default_factory=list)


# Deletes demonstrations that nobody needs any more.
class DemoCleanupService:
    """Removes old demo sessions, one after another.

    Only records with a ``demo_session_id`` are ever touched. Those of evaluators and
    ordinary users have none. Neither have demonstrations from before the isolation:
    nobody can say for sure whose they are, so they stay.
    """

    # Stores what is needed.
    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], retention: timedelta
    ) -> None:
        """Create the service.

        Args:
            session_factory: Creates one session for each short transaction.
            retention: How long the records are kept after a session has ended.
        """
        self._session_factory = session_factory
        self._retention = retention

    # Shows what would be deleted.
    async def preview(self, limit: int) -> CleanupResult:
        """Count the records that ``run`` would delete.

        Args:
            limit: Most sessions to look at.

        Returns:
            What would happen.
        """
        # PostgreSQL itself refuses every change in here.
        async with self._session_factory() as session, read_only_transaction(session):
            cleanup = DemoCleanupRepository(session)
            session_ids = await cleanup.find_removable(self._retention, limit)
            return CleanupResult(
                records=await cleanup.count_records(session_ids),
                waiting=await cleanup.count_waiting(self._retention),
            )

    # Deletes them.
    async def run(self, limit: int) -> CleanupResult:
        """Delete old sessions with everything that belongs to them.

        Each session has a transaction of its own. So locks are held only for a moment,
        and after an interruption, every session is either complete or gone.

        Args:
            limit: Most sessions to delete.

        Returns:
            What has happened.
        """
        async with self._session_factory() as session:
            cleanup = DemoCleanupRepository(session)
            session_ids = await cleanup.find_removable(self._retention, limit)

        deleted: Counter[str] = Counter()
        refused = []
        for session_id in session_ids:
            details = {"demo_session_id": str(session_id)}
            try:
                async with self._session_factory.begin() as session:
                    cleanup = DemoCleanupRepository(session)
                    if not await cleanup.lock_if_removable(session_id, self._retention):
                        continue
                    counts = await cleanup.delete(session_id)
            except IntegrityError:
                # The database has protected somebody else's record. A person should
                # find out how it got there. All other sessions are still cleaned up.
                logger.warning("Demo session is still referenced", extra=details)
                refused.append(session_id)
                continue
            # Counted after the block, so only once it is really committed.
            deleted.update(counts)
            logger.info("Demo session deleted", extra=details)

        async with self._session_factory() as session:
            waiting = await DemoCleanupRepository(session).count_waiting(
                self._retention
            )
        return CleanupResult(deleted, waiting, refused)
