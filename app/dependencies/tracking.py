"""Assembly of the tracking layers."""

from functools import partial

from fastapi import Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.controllers.tracking import TrackingController
from app.core.config import Settings
from app.dependencies.orders import create_order_service
from app.dependencies.riders import create_rider_location_repository
from app.repositories.tracking_pubsub import TrackingPublisher
from app.services.tracking import TrackingService
from app.services.tracking_gateway import TrackingGateway
from app.services.tracking_notifier import TrackingNotifier


# Builds the notifier, for the API and for the dispatch worker.
def create_tracking_notifier(settings: Settings, redis: Redis) -> TrackingNotifier:
    """Connect the notifier to Redis.

    Args:
        settings: Application settings.
        redis: The shared Redis client of this process.

    Returns:
        A notifier ready to use.
    """
    return TrackingNotifier(
        TrackingPublisher(redis, settings.redis_key_prefix),
        settings.tracking_notify_timeout_seconds,
    )


# Builds the shared gateway of a process.
def create_tracking_gateway(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis
) -> TrackingGateway:
    """Connect the gateway to PostgreSQL and Redis.

    Args:
        settings: Application settings.
        session_factory: Creates database sessions.
        redis: The application's shared Redis client.

    Returns:
        A gateway that does not run yet.
    """
    return TrackingGateway(
        session_factory,
        create_rider_location_repository(settings, redis),
        redis,
        settings,
    )


# Builds the tracking controller for one request.
async def get_tracking_controller(request: Request) -> TrackingController:
    """Connect the tracking layers to the shared resources.

    There is no database session here: it would stay open as long as the stream.

    Args:
        request: The current request, used to reach the shared resources.

    Returns:
        A controller ready to handle the request.
    """
    state = request.app.state
    settings: Settings = state.settings
    timeout_seconds = settings.tracking_operation_timeout_seconds
    service = TrackingService(
        state.session_factory,
        partial(create_order_service, settings, state.tracking_notifier),
        state.tracking_gateway,
        timeout_seconds,
        settings.tracking_heartbeat_seconds,
    )
    return TrackingController(service, timeout_seconds)
