"""Endpoints of the demonstration. Only available when DEMO_MODE_ENABLED is true."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.controllers.demo import DemoPaymentController, DemoSessionController
from app.core.config import Settings
from app.core.security import Actor, ActorRole
from app.dependencies.auth import require_role
from app.dependencies.caching import forbid_caching
from app.dependencies.client import ClientAddress
from app.dependencies.demo import (
    SESSION_COOKIE,
    SessionSecret,
    find_demo_session,
    get_demo_payment_controller,
    get_demo_session_controller,
    require_demo_header,
    require_demo_session,
)
from app.repositories.demo_sessions import DemoSession
from app.schemas.common import ErrorResponse
from app.schemas.demo import (
    DemoSessionResponse,
    DemoSessionStatusResponse,
    RestaurantListResponse,
    StartDemoRequest,
)
from app.schemas.orders import OrderResponse

_COOKIE_PATH = "/api/demo"


router = APIRouter(
    prefix=_COOKIE_PATH, tags=["Demo"], dependencies=[Depends(forbid_caching)]
)

_NO_SESSION = {
    status.HTTP_401_UNAUTHORIZED: {
        "model": ErrorResponse,
        "description": "There is no active demo session",
    }
}


# Handles POST /api/demo/session.
@router.post(
    "/session",
    status_code=status.HTTP_201_CREATED,
    # The second one counts the requests of visitors who already have a session.
    # Everybody else needs the code, and the attempts to enter it are counted.
    dependencies=[Depends(require_demo_header), Depends(find_demo_session)],
    responses={
        status.HTTP_200_OK: {
            "model": DemoSessionResponse,
            "description": "The visitor already has a session; nothing was created",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The access code is wrong, or X-Demo-Request is missing",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Too many attempts, or too many new sessions",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "Too many sessions are running",
        },
    },
)
async def start_demo(
    body: StartDemoRequest,
    request: Request,
    response: Response,
    client: ClientAddress,
    controller: Annotated[DemoSessionController, Depends(get_demo_session_controller)],
    secret: SessionSecret = None,
) -> DemoSessionResponse:
    """Start a demonstration with its own customers, restaurants and riders.

    The session is kept in an HttpOnly cookie. This is not a user registration.
    """
    secret, session, created = await controller.start(secret, body, client)
    if not created:
        response.status_code = status.HTTP_200_OK
    settings: Settings = request.app.state.settings
    response.set_cookie(
        SESSION_COOKIE,
        secret,
        max_age=session.expires_in_seconds,
        # Sent only to these endpoints, never to the ordinary API.
        path=_COOKIE_PATH,
        # JavaScript cannot read it, not even malicious code within our own page.
        httponly=True,
        secure=settings.demo_cookie_secure,
        # Not sent with requests that another website causes.
        samesite="strict",
    )
    return session


# Handles GET /api/demo/session.
@router.get("/session")
async def get_demo(
    session: Annotated[DemoSession | None, Depends(find_demo_session)],
    controller: Annotated[DemoSessionController, Depends(get_demo_session_controller)],
) -> DemoSessionStatusResponse:
    """Return the visitor's session with new tokens, or null if there is none."""
    return DemoSessionStatusResponse(
        session=await controller.describe(session) if session else None
    )


# Handles DELETE /api/demo/session.
@router.delete(
    "/session",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_demo_header)],
)
async def end_demo(
    request: Request,
    response: Response,
    controller: Annotated[DemoSessionController, Depends(get_demo_session_controller)],
    secret: SessionSecret = None,
) -> None:
    """End the visitor's session. Without a session, nothing happens."""
    await controller.end(secret)
    settings: Settings = request.app.state.settings
    # A browser only deletes a cookie if path and attributes match.
    response.delete_cookie(
        SESSION_COOKIE,
        path=_COOKIE_PATH,
        httponly=True,
        secure=settings.demo_cookie_secure,
        samesite="strict",
    )


# Handles GET /api/demo/restaurants.
@router.get("/restaurants", responses=_NO_SESSION)
async def list_demo_restaurants(
    session: Annotated[DemoSession, Depends(require_demo_session)],
    controller: Annotated[DemoSessionController, Depends(get_demo_session_controller)],
) -> RestaurantListResponse:
    """List the restaurants of the visitor's session, and no others."""
    return await controller.list_restaurants(session)


# Handles POST /api/demo/orders/{order_id}/payment.
@router.post(
    "/orders/{order_id}/payment",
    dependencies=[Depends(require_demo_header)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "There is no active demo session, or no valid token",
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The order is not part of the visitor's session",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The order does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "The order was cancelled",
        },
    },
)
async def simulate_payment(
    order_id: uuid.UUID,
    session: Annotated[DemoSession, Depends(require_demo_session)],
    customer: Annotated[Actor, Depends(require_role(ActorRole.CUSTOMER))],
    controller: Annotated[DemoPaymentController, Depends(get_demo_payment_controller)],
) -> OrderResponse:
    """Pay for an order with simulated money.

    There is no request body: the server takes the amount from the order. Repeating the
    request changes nothing.
    """
    return await controller.pay(session, customer, order_id)
