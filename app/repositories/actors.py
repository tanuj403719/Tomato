"""Database operations on customers, restaurants and riders."""

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Customer, Restaurant, Rider


# Writes actors. It never commits: the service does.
class ActorRepository:
    """Queries for the people and restaurants that use the system."""

    # Stores the session used by every query.
    def __init__(self, session: AsyncSession) -> None:
        """Create the repository.

        Args:
            session: Session whose transaction the service controls.
        """
        self._session = session

    # Saves many actors at once.
    async def add_actors(self, actors: Sequence[Customer | Restaurant | Rider]) -> None:
        """Insert actors and give each its ID.

        SQLAlchemy combines the rows of one table into large INSERT
        statements, instead of sending one statement per actor.

        Args:
            actors: Unsaved actors.
        """
        self._session.add_all(actors)
        await self._session.flush()
