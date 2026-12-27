"""Database operations on customers, restaurants and riders."""

import uuid
from collections.abc import Sequence

from sqlalchemy import select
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

    # Loads customers that somebody may see.
    async def find_customers(
        self, customer_ids: Sequence[uuid.UUID]
    ) -> Sequence[Customer]:
        """Load customers with a single query.

        Args:
            customer_ids: Customers to load. There is deliberately no way to ask for all
                of them.

        Returns:
            The customers that exist, sorted by name.
        """
        result = await self._session.scalars(
            select(Customer)
            .where(Customer.id.in_(customer_ids))
            .order_by(Customer.name, Customer.id)
        )
        return result.all()

    # Loads riders that somebody may see.
    async def find_riders(self, rider_ids: Sequence[uuid.UUID]) -> Sequence[Rider]:
        """Load riders with a single query.

        Args:
            rider_ids: Riders to load. There is deliberately no way to ask for all of
                them.

        Returns:
            The riders that exist, sorted by name.
        """
        result = await self._session.scalars(
            select(Rider).where(Rider.id.in_(rider_ids)).order_by(Rider.name, Rider.id)
        )
        return result.all()

    # Loads restaurants that somebody may see.
    async def find_restaurants(
        self, restaurant_ids: Sequence[uuid.UUID]
    ) -> Sequence[Restaurant]:
        """Load restaurants with a single query.

        Args:
            restaurant_ids: Restaurants to load. There is deliberately no way to
                ask for all of them.

        Returns:
            The restaurants that exist, sorted by name.
        """
        result = await self._session.scalars(
            select(Restaurant)
            .where(Restaurant.id.in_(restaurant_ids))
            .order_by(Restaurant.name, Restaurant.id)
        )
        return result.all()
