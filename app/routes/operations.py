"""Endpoints of the control center.

There are two groups with nothing in common except the subject:

- ``/api/demo/operations``: what visitors may see, which is only their own
  demonstration. Needs the cookie of the demo session. Exists when DEMO_MODE_ENABLED is
  true.
- ``/api/operations``: the queues of the whole system. Needs the cookie of an operator.
  Exists when OPERATIONS_MODE_ENABLED is true.

No endpoint takes the ID of a demonstration. There is nothing that could be tried out.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.controllers.operations import DemoOperationsController, OperatorController
from app.core.config import Settings
from app.dependencies.caching import forbid_caching
from app.dependencies.client import ClientAddress
from app.dependencies.demo import require_demo_header, require_demo_session
from app.dependencies.operations import (
    OPERATOR_COOKIE,
    get_demo_operations_controller,
    get_operator_controller,
    limit_operations,
    name_demo_session,
    require_operator,
)
from app.models.enums import DispatchStatus, OrderStatus
from app.repositories.demo_sessions import DemoSession
from app.repositories.operations import ActivityKind
from app.schemas.common import ErrorResponse
from app.schemas.operations import (
    ActivityListResponse,
    DispatchTimingsResponse,
    FleetResponse,
    OperationsOrderListResponse,
    OperatorSessionResponse,
    OperatorSignInRequest,
    OrderTraceResponse,
    OverviewResponse,
    SystemResponse,
    WorkersResponse,
)

demo_router = APIRouter(
    prefix="/api/demo/operations",
    tags=["Control center"],
    # The second one also refuses everybody without a session. It is here and not at
    # each endpoint, so no new endpoint can forget it.
    dependencies=[
        Depends(forbid_caching),
        Depends(name_demo_session),
        Depends(limit_operations),
    ],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "There is no active demo session",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Too many requests; Retry-After says how long to wait",
        },
    },
)

# The visitor's own demonstration, found through the cookie.
OwnDemo = Annotated[DemoSession, Depends(require_demo_session)]
Controller = Annotated[
    DemoOperationsController, Depends(get_demo_operations_controller)
]
PageCursor = Annotated[
    str | None,
    Query(alias="cursor", max_length=200, description="`next_cursor` of the last page"),
]


# Handles GET /api/demo/operations/overview.
@demo_router.get("/overview")
async def read_overview(demo: OwnDemo, controller: Controller) -> OverviewResponse:
    """Return the state of the visitor's demonstration in numbers."""
    return await controller.read_overview(demo)


# Handles GET /api/demo/operations/riders.
@demo_router.get("/riders")
async def read_fleet(demo: OwnDemo, controller: Controller) -> FleetResponse:
    """Return the riders with position, presence, load and open offers."""
    return await controller.read_fleet(demo)


# Handles GET /api/demo/operations/orders.
@demo_router.get("/orders")
async def list_orders(
    demo: OwnDemo,
    controller: Controller,
    statuses: Annotated[
        list[OrderStatus],
        Query(
            alias="status",
            default_factory=list,
            max_length=len(OrderStatus),
            description="Only these statuses of the food. Repeat it for several.",
        ),
    ],
    dispatch_statuses: Annotated[
        list[DispatchStatus],
        Query(
            alias="dispatch_status",
            default_factory=list,
            max_length=len(DispatchStatus),
            description="Only these statuses of the search. Repeat it for several.",
        ),
    ],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: PageCursor = None,
) -> OperationsOrderListResponse:
    """List the orders of the visitor's demonstration, newest first."""
    return await controller.list_orders(
        demo, statuses, dispatch_statuses, cursor, limit
    )


# Handles GET /api/demo/operations/orders/{order_id}.
@demo_router.get(
    "/orders/{order_id}",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "The visitor's demonstration has no such order",
        }
    },
)
async def trace_order(
    order_id: uuid.UUID, demo: OwnDemo, controller: Controller
) -> OrderTraceResponse:
    """Return an order with its history, its event, its search and its offers."""
    return await controller.trace_order(demo, order_id)


# Handles GET /api/demo/operations/activity.
@demo_router.get("/activity")
async def list_activity(
    demo: OwnDemo,
    controller: Controller,
    kinds: Annotated[
        list[ActivityKind],
        Query(
            alias="kind",
            default_factory=list,
            max_length=len(ActivityKind),
            description="Only these kinds. Repeat it for several.",
        ),
    ],
    order_id: Annotated[
        uuid.UUID | None, Query(description="Only what happened to this order")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: PageCursor = None,
) -> ActivityListResponse:
    """List what has happened, newest first, from the records of each step."""
    return await controller.list_activity(demo, kinds, order_id, cursor, limit)


# Handles GET /api/demo/operations/metrics.
@demo_router.get("/metrics")
async def read_metrics(
    demo: OwnDemo, controller: Controller
) -> DispatchTimingsResponse:
    """Return how long the steps of the visitor's own orders took."""
    return await controller.read_timings(demo)


# Handles GET /api/demo/operations/workers.
@demo_router.get("/workers")
async def read_workers(controller: Controller) -> WorkersResponse:
    """Return whether the background workers work.

    All demonstrations share the workers. So this reveals nothing about anybody: neither
    what they are doing nor for whom.
    """
    return await controller.read_workers()


_OPERATOR_PATH = "/api/operations"

operator_router = APIRouter(
    prefix=_OPERATOR_PATH,
    tags=["Operators"],
    dependencies=[Depends(forbid_caching)],
)


# Handles POST /api/operations/session.
@operator_router.post(
    "/session",
    dependencies=[Depends(require_demo_header)],
    responses={
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "The operator code is wrong, or X-Demo-Request is missing",
        },
        status.HTTP_429_TOO_MANY_REQUESTS: {
            "model": ErrorResponse,
            "description": "Too many attempts",
        },
    },
)
async def sign_in(
    body: OperatorSignInRequest,
    request: Request,
    response: Response,
    client: ClientAddress,
    controller: Annotated[OperatorController, Depends(get_operator_controller)],
) -> OperatorSessionResponse:
    """Sign in as an operator. The proof is kept in an HttpOnly cookie."""
    token, session = await controller.sign_in(body, client)
    settings: Settings = request.app.state.settings
    response.set_cookie(
        OPERATOR_COOKIE,
        token,
        max_age=session.expires_in_seconds,
        # Sent only to these endpoints.
        path=_OPERATOR_PATH,
        # JavaScript cannot read it.
        httponly=True,
        secure=settings.operations_cookie_secure,
        # Not sent with requests that another website causes.
        samesite="strict",
    )
    return session


# Handles DELETE /api/operations/session.
@operator_router.delete(
    "/session",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_demo_header)],
)
async def sign_out(request: Request, response: Response) -> None:
    """Remove the cookie from this browser."""
    settings: Settings = request.app.state.settings
    # A browser only deletes a cookie if path and attributes match.
    response.delete_cookie(
        OPERATOR_COOKIE,
        path=_OPERATOR_PATH,
        httponly=True,
        secure=settings.operations_cookie_secure,
        samesite="strict",
    )


# Handles GET /api/operations/system.
@operator_router.get(
    "/system",
    dependencies=[Depends(require_operator)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "Nobody is signed in as an operator",
        }
    },
)
async def read_system(
    controller: Annotated[OperatorController, Depends(get_operator_controller)],
) -> SystemResponse:
    """Return the workers and queues of everybody together.

    It also answers when PostgreSQL or Redis is down. The parts that could not be read
    are null.
    """
    return await controller.read_system()
