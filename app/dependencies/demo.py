"""FastAPI dependencies of the demonstration."""

from typing import Annotated

from fastapi import Cookie, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.demo import DemoPaymentController, DemoSessionController
from app.controllers.orders import OrderController
from app.controllers.payments import PaymentController
from app.core.config import Settings
from app.dependencies.database import get_db_session
from app.dependencies.orders import create_order_service, get_order_controller
from app.dependencies.payments import get_payment_controller
from app.dependencies.riders import create_rider_location_repository
from app.exceptions.demo import DemoHeaderMissingError, DemoSessionRequiredError
from app.repositories.actors import ActorRepository
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.demo_sessions import DemoSession, DemoSessionRepository
from app.services.demo_limits import DemoLimits
from app.services.demo_payments import DemoPaymentService
from app.services.demo_sessions import DemoSessionService

SESSION_COOKIE = "tomato_demo_session"

# The value of the cookie, or None if the visitor has none.
SessionSecret = Annotated[
    str | None, Cookie(alias=SESSION_COOKIE, include_in_schema=False)
]


# Refuses requests that another website could have caused.
async def require_demo_header(
    x_demo_request: Annotated[
        str | None, Header(description="Any value; proves that our website asks")
    ] = None,
) -> None:
    """Protect requests that change something against CSRF.

    The browser adds the cookie by itself, also if another website sends the request.
    But another website cannot add a header of its own: the browser first asks our
    server for permission, and our server does not give it (there is no CORS setup).

    Args:
        x_demo_request: Content of the ``X-Demo-Request`` header.

    Raises:
        DemoHeaderMissingError: If the header is missing.
    """
    if not x_demo_request:
        raise DemoHeaderMissingError


# Builds the service that manages demo sessions.
async def get_demo_session_service(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> DemoSessionService:
    """Connect the service to PostgreSQL and Redis.

    Args:
        request: The current request, used to reach the shared objects.
        session: Database session of this request.

    Returns:
        A service ready to use.
    """
    state = request.app.state
    settings: Settings = state.settings
    return DemoSessionService(
        settings,
        session,
        DemoSessionRepository(state.redis, settings.redis_key_prefix),
        DemoScopeRepository(session),
        create_rider_location_repository(settings, state.redis),
        ActorRepository(session),
    )


# Finds the visitor's session.
async def find_demo_session(
    request: Request,
    service: Annotated[DemoSessionService, Depends(get_demo_session_service)],
    secret: SessionSecret = None,
) -> DemoSession | None:
    """Return the session that belongs to the cookie, and count the request.

    Args:
        request: The current request, used to reach the shared limits.
        service: Service that manages the sessions.
        secret: Value of the cookie.

    Returns:
        The session, or None if there is none or it has ended.

    Raises:
        TooManyRequestsError: If the demonstration sends too many requests.
    """
    if not secret:
        return None
    session = await service.find(secret)
    if session is not None:
        limits: DemoLimits = request.app.state.demo_limits
        limits.count_request(session.id)
    return session


# Refuses visitors without a session.
async def require_demo_session(
    session: Annotated[DemoSession | None, Depends(find_demo_session)],
) -> DemoSession:
    """Return the visitor's session.

    Args:
        session: The session, if there is one.

    Returns:
        The same session.

    Raises:
        DemoSessionRequiredError: If there is none.
    """
    if session is None:
        raise DemoSessionRequiredError
    return session


# Builds the session controller for one request.
async def get_demo_session_controller(
    request: Request,
    service: Annotated[DemoSessionService, Depends(get_demo_session_service)],
) -> DemoSessionController:
    """Connect the layers that manage demo sessions.

    Args:
        request: The current request, used to reach the settings.
        service: Service that manages the sessions.

    Returns:
        A controller ready to handle the request.
    """
    return DemoSessionController(service, request.app.state.settings)


# Builds the payment controller for one request.
def get_demo_payment_controller(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    payments: Annotated[PaymentController, Depends(get_payment_controller)],
    orders: Annotated[OrderController, Depends(get_order_controller)],
) -> DemoPaymentController:
    """Connect the simulated payment system with the existing payment code.

    FastAPI creates only one database session per request, so all parts share it.

    Args:
        request: The current request, used to reach the shared objects.
        session: Database session of this request.
        payments: The existing handler of payment webhooks.
        orders: The existing handler of order requests.

    Returns:
        A controller ready to handle the request.
    """
    settings: Settings = request.app.state.settings
    service = DemoPaymentService(
        session,
        create_order_service(settings, request.app.state.tracking_notifier, session),
        settings.payment_webhook_secret,
    )
    return DemoPaymentController(service, payments, orders)
