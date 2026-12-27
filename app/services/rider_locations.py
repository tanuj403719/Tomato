"""Business rules for rider locations and the search for nearby riders."""

import logging
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import Actor
from app.exceptions.riders import RiderAccessDeniedError, RiderNotFoundError
from app.models import Rider
from app.repositories.rider_locations import RiderLocationRepository, RiderPosition
from app.repositories.riders import RiderRepository
from app.schemas.riders import MAX_LATITUDE

logger = logging.getLogger(__name__)

# Small enough that one batch blocks Redis for only a moment.
CLEANUP_BATCH_SIZE = 500
# How much further each round of a search looks than the one before.
_WIDENING_FACTOR = 4


# Describes a rider who could be offered an order.
@dataclass(frozen=True)
class NearbyRider:
    """An online rider with room for another order.

    Attributes:
        rider_id: The rider.
        distance_km: Straight-line distance from the restaurant.
        latitude: Degrees north.
        longitude: Degrees east.
        free_capacity: How many further orders the rider can take.
    """

    rider_id: uuid.UUID
    distance_km: float
    latitude: float
    longitude: float
    free_capacity: int


# Describes how a rider is doing.
@dataclass(frozen=True)
class RiderStatus:
    """What PostgreSQL and Redis know about one rider.

    Attributes:
        rider: The stored rider.
        active_orders: Number of orders they are carrying.
        position: Last known position, or None if there is none.
    """

    rider: Rider
    active_orders: int
    position: RiderPosition | None


# Tracks where riders are and finds those near a restaurant.
class RiderLocationService:
    """Combines live positions in Redis with rider data in PostgreSQL."""

    # Stores what is needed to work with rider locations.
    def __init__(
        self,
        session: AsyncSession,
        locations: RiderLocationRepository,
        riders: RiderRepository,
        default_radius_km: float,
        max_candidates: int,
    ) -> None:
        """Create the service.

        Args:
            session: Session used to control database transactions.
            locations: Rider positions in Redis.
            riders: Rider queries that use the same session.
            default_radius_km: Search radius when none is given.
            max_candidates: Most riders one search examines.
        """
        self._session = session
        self._locations = locations
        self._riders = riders
        self._default_radius_km = default_radius_km
        self._max_candidates = max_candidates

    # Stores a rider's new position.
    async def update_location(
        self, actor: Actor, rider_id: uuid.UUID, latitude: float, longitude: float
    ) -> datetime:
        """Record where a rider is, which also makes the rider online.

        PostgreSQL is only asked about riders who are not in Redis yet. Those
        who are were checked when they were added. Updates arrive every few
        seconds from every rider, so this avoids almost all database queries.

        Args:
            actor: The authenticated rider.
            rider_id: Rider from the URL.
            latitude: Degrees north.
            longitude: Degrees east.

        Returns:
            When the position was recorded.

        Raises:
            RiderAccessDeniedError: If the rider acts for someone else.
            RiderNotFoundError: If the rider does not exist in the scope of the
                token.
            redis.exceptions.RedisError: If the position was not stored.
        """
        if actor.id != rider_id:
            raise RiderAccessDeniedError

        # The signed scope of the token chooses the index. Below, PostgreSQL confirms
        # that the rider really belongs there before they are added to it.
        locations = self._locations.for_scope(actor.demo_session_id)
        recorded_at = await locations.save(
            rider_id, latitude, longitude, add_unknown=False
        )
        if recorded_at is None:
            # The block returns the database connection to the pool before
            # Redis is called again.
            async with self._session.begin():
                rider_exists = await self._riders.rider_exists(
                    rider_id, actor.demo_session_id
                )
            if not rider_exists:
                raise RiderNotFoundError
            recorded_at = await locations.save(
                rider_id, latitude, longitude, add_unknown=True
            )
        return recorded_at

    # Describes a rider to themselves.
    async def get_status(self, actor: Actor, rider_id: uuid.UUID) -> RiderStatus:
        """Return how busy a rider is, and whether dispatch sees them as online.

        The orders are counted in PostgreSQL, over all active ones. Counting them on a
        page of the order list would be wrong as soon as there is a second page.

        Args:
            actor: The authenticated rider.
            rider_id: Rider from the URL.

        Returns:
            The current state.

        Raises:
            RiderAccessDeniedError: If the rider asks about someone else.
            RiderNotFoundError: If the rider does not exist.
            redis.exceptions.RedisError: If nobody can say whether they are online.
        """
        if actor.id != rider_id:
            raise RiderAccessDeniedError("You can only see your own status")
        async with self._session.begin():
            found = await self._riders.find_with_active_orders(rider_id)
        if found is None:
            raise RiderNotFoundError
        rider, active_orders = found
        # The stored scope, not that of the token, so this works for every rider.
        position = await self._locations.for_scope(rider.demo_session_id).find(rider_id)
        return RiderStatus(rider, active_orders, position)

    # Finds riders who could deliver an order.
    async def find_nearby_riders(
        self,
        latitude: float,
        longitude: float,
        radius_km: float | None = None,
        limit: int = 10,
        excluded: Collection[uuid.UUID] = frozenset(),
        demo_session_id: uuid.UUID | None = None,
    ) -> list[NearbyRider]:
        """Return the nearest online riders with room for another order.

        This is a suggestion, not a reservation. A moment later a rider may
        have accepted another order, so the acceptance transaction must check
        everything again while holding its locks.

        Do not call this inside a transaction: it uses its own short ones.

        Args:
            latitude: Restaurant's latitude.
            longitude: Restaurant's longitude.
            radius_km: Largest straight-line distance; the configured default
                when omitted.
            limit: Most riders to return.
            excluded: Riders to leave out. They do not count towards the limit,
                so farther riders are found in their place.
            demo_session_id: Demonstration in which to search, or None for the
                ordinary riders. Riders of another scope are neither returned nor do
                they take up a place among the examined ones.

        Returns:
            Suitable riders, nearest first. Empty if there are none.
        """
        # Redis cannot search beyond the edge of its map.
        if abs(latitude) > MAX_LATITUDE:
            return []
        radius = self._default_radius_km if radius_km is None else radius_km
        # Examine more than needed, because some will be stale or full.
        count = min((limit + len(excluded)) * _WIDENING_FACTOR, self._max_candidates)

        locations = self._locations.for_scope(demo_session_id)
        nearby: list[NearbyRider] = []
        checked: set[uuid.UUID] = set(excluded)
        while True:
            online, may_have_more = await locations.search(
                latitude, longitude, radius, count
            )
            # Redis always starts from the nearest rider, so skip those who
            # were excluded or examined in an earlier round.
            new = [rider for rider in online if rider.rider_id not in checked]
            checked.update(rider.rider_id for rider in new)
            if new:
                async with self._session.begin():
                    free_capacity = await self._riders.find_free_capacity(
                        [rider.rider_id for rider in new], demo_session_id
                    )
                nearby += [
                    NearbyRider(
                        rider_id=rider.rider_id,
                        distance_km=rider.distance_km,
                        latitude=rider.latitude,
                        longitude=rider.longitude,
                        free_capacity=free_capacity[rider.rider_id],
                    )
                    for rider in new
                    if rider.rider_id in free_capacity
                ]

            if len(nearby) >= limit or not may_have_more:
                break
            if count >= self._max_candidates:
                # There may be suitable riders whom we did not look at.
                logger.warning(
                    "Rider search stopped at its limit",
                    extra={"examined": count, "suitable": len(nearby)},
                )
                break
            count = min(count * _WIDENING_FACTOR, self._max_candidates)

        # Riders move between rounds, so later finds may be closer.
        nearby.sort(key=lambda rider: rider.distance_km)
        return nearby[:limit]

    # Deletes the positions of riders who are offline.
    async def remove_stale_riders(self, age_seconds: int | None = None) -> int:
        """Remove every stale ordinary rider from Redis, one batch at a time.

        Searches ignore stale riders anyway. Removing them keeps the index
        small. Other Redis commands can run between two batches. Positions of
        demonstrations are not touched: Redis lets them expire by itself.

        Args:
            age_seconds: Remove only riders who were silent for longer than this.
                By default, all who are offline.

        Returns:
            How many riders were removed.
        """
        total = 0
        while True:
            removed = await self._locations.remove_stale(
                CLEANUP_BATCH_SIZE, age_seconds
            )
            total += removed
            if removed < CLEANUP_BATCH_SIZE:
                break
        if total:
            logger.info("Stale riders removed", extra={"count": total})
        return total
