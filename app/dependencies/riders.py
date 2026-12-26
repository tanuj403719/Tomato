"""Assembly of the rider layers."""

from typing import Annotated

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.riders import (
    OfferAcceptanceController,
    RiderController,
    RiderOfferController,
)
from app.core.config import Settings
from app.dependencies.database import get_db_session
from app.repositories.rider_locations import RiderLocationRepository
from app.repositories.rider_offers import RiderOfferRepository
from app.repositories.riders import RiderRepository
from app.services.offer_acceptance import OfferAcceptanceService
from app.services.rider_locations import RiderLocationService
from app.services.rider_offers import RiderOfferService


# Builds access to the rider positions.
def create_rider_location_repository(
    settings: Settings, redis: Redis
) -> RiderLocationRepository:
    """Connect the location repository to Redis.

    Args:
        settings: Settings with the key prefix and the inactivity limit.
        redis: The application's shared Redis client.

    Returns:
        A repository ready to use.
    """
    return RiderLocationRepository(
        redis, settings.redis_key_prefix, settings.rider_inactivity_timeout_seconds
    )


# Builds the location service, also for code that handles no HTTP request.
def create_rider_location_service(
    settings: Settings, session: AsyncSession, redis: Redis
) -> RiderLocationService:
    """Connect the location service to its data sources.

    Args:
        settings: Application settings.
        session: Database session for this unit of work.
        redis: The application's shared Redis client.

    Returns:
        A service ready to use.
    """
    return RiderLocationService(
        session,
        create_rider_location_repository(settings, redis),
        RiderRepository(session),
        settings.rider_search_radius_km,
        settings.rider_search_max_candidates,
    )


# Builds the rider controller for one request.
async def get_rider_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> RiderController:
    """Connect the rider layers to the request's session and shared Redis.

    Args:
        request: The current request, used to reach settings and Redis.
        session: Database session of this request. It borrows a connection
            only if a query is needed.

    Returns:
        A controller ready to handle the request.
    """
    state = request.app.state
    return RiderController(
        create_rider_location_service(state.settings, session, state.redis)
    )


# Builds the offer controller for one request.
async def get_rider_offer_controller(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RiderOfferController:
    """Connect the offer layers to the request's session.

    Args:
        session: Database session of this request.

    Returns:
        A controller ready to handle the request.
    """
    return RiderOfferController(RiderOfferService(RiderOfferRepository(session)))


# Builds the acceptance controller for one request.
async def get_offer_acceptance_controller(
    request: Request,
) -> OfferAcceptanceController:
    """Connect the acceptance layers to PostgreSQL and Redis.

    The service gets the session factory instead of one session, because every
    attempt needs a new one.

    Args:
        request: The current request, used to reach the shared resources.

    Returns:
        A controller ready to handle the request.
    """
    state = request.app.state
    return OfferAcceptanceController(
        OfferAcceptanceService(
            state.session_factory,
            create_rider_location_repository(state.settings, state.redis),
            state.tracking_notifier,
            state.settings.offer_acceptance_timeout_seconds,
        )
    )
