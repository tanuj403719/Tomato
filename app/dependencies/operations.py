"""FastAPI dependencies of the control center."""

from typing import Annotated

from fastapi import Cookie, Depends, Request, Response
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.controllers.operations import DemoOperationsController, OperatorController
from app.core.config import Settings
from app.core.security import is_operator_token
from app.dependencies.database import get_db_session
from app.dependencies.demo import require_demo_session
from app.dependencies.riders import create_rider_location_repository
from app.exceptions.operations import OperatorSignInRequiredError
from app.repositories.attempts import AttemptRepository
from app.repositories.demo_sessions import DemoSession
from app.repositories.redis_streams import DispatchStreamMonitor
from app.repositories.worker_heartbeats import WorkerHeartbeatRepository
from app.services.demo_limits import DemoLimits
from app.services.operations import OperationsService
from app.services.operator_access import OperatorAccessService
from app.services.system_monitor import SystemMonitor

OPERATOR_COOKIE = "tomato_operator"
# Names the demonstration that an answer is about.
DEMO_SESSION_HEADER = "X-Demo-Session"


# Builds the monitor that all requests share.
def create_system_monitor(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    redis: Redis,
) -> SystemMonitor:
    """Connect the monitor to both servers.

    There is one per API process, because it remembers its latest answer for all
    callers.

    Args:
        settings: Names of the keys and limits.
        session_factory: Creates one database session for each reading.
        redis: Shared Redis client.

    Returns:
        A monitor ready to use. It does nothing until somebody asks.
    """
    return SystemMonitor(
        session_factory,
        WorkerHeartbeatRepository(redis, settings.redis_key_prefix),
        DispatchStreamMonitor(
            redis,
            settings.redis_key_prefix,
            settings.dispatch_stream_name,
            settings.dispatch_consumer_group,
        ),
        timeout_seconds=settings.health_check_timeout_seconds,
        max_age_seconds=settings.system_metrics_max_age_seconds,
    )


# Says whose data an answer contains.
async def name_demo_session(
    response: Response, demo: Annotated[DemoSession, Depends(require_demo_session)]
) -> None:
    """Refuse visitors without a session, and write its ID into the answer.

    All tabs of a browser share one cookie. If a visitor starts a new demonstration in
    another tab, the first tab gets answers about the new one. With the ID, it notices
    that at once and does not mix the two.

    The ID is only a name and grants nothing. We never read it from a request.

    Args:
        response: The response that is being prepared.
        demo: The visitor's session, found through the cookie.
    """
    response.headers[DEMO_SESSION_HEADER] = str(demo.id)


# Limits how often the control center asks.
async def limit_operations(
    request: Request, demo: Annotated[DemoSession, Depends(require_demo_session)]
) -> None:
    """Count one question of a visitor about the own demonstration.

    Args:
        request: The current request, used to reach the shared limits.
        demo: The visitor's session, found through the cookie.

    Raises:
        TooManyRequestsError: If there were too many.
    """
    limits: DemoLimits = request.app.state.demo_limits
    limits.count_operations_request(demo.id)


# Builds the controller for visitors.
def get_demo_operations_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> DemoOperationsController:
    """Connect the layers that describe one demonstration.

    The controller itself knows no demonstration. Each route passes the one that
    ``require_demo_session`` has found.

    Args:
        request: The current request, used to reach the shared objects.
        session: Database session of this request.
    """
    state = request.app.state
    settings: Settings = state.settings
    return DemoOperationsController(
        OperationsService(
            session, create_rider_location_repository(settings, state.redis)
        ),
        state.system_monitor,
        settings,
    )


# Builds the controller for operators.
def get_operator_controller(request: Request) -> OperatorController:
    """Connect the layers for operators.

    Args:
        request: The current request, used to reach the shared objects.
    """
    state = request.app.state
    settings: Settings = state.settings
    return OperatorController(
        OperatorAccessService(
            settings,
            AttemptRepository(
                state.redis, f"{settings.redis_key_prefix}:operations:attempts"
            ),
        ),
        state.system_monitor,
        settings,
    )


# Refuses everybody who is not signed in as an operator.
async def require_operator(
    request: Request,
    token: Annotated[
        str | None, Cookie(alias=OPERATOR_COOKIE, include_in_schema=False)
    ] = None,
) -> None:
    """Check the proof in the cookie.

    It needs neither PostgreSQL nor Redis. So operators can look at the system exactly
    when one of them is down.

    Args:
        request: The current request, used to reach the settings.
        token: Value of the cookie.

    Raises:
        OperatorSignInRequiredError: If it is missing, wrong or too old.
    """
    settings: Settings = request.app.state.settings
    if not token or not is_operator_token(
        token, settings.jwt_secret, settings.operations_access_code
    ):
        raise OperatorSignInRequiredError
