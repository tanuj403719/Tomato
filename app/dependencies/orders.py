"""Assembly of the order layers."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.orders import OrderController
from app.core.config import Settings
from app.dependencies.database import get_db_session
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.orders import OrderRepository
from app.services.orders import OrderService
from app.services.tracking_notifier import TrackingNotifier


# Builds the order service, also for code with a session of its own.
def create_order_service(
    settings: Settings, notifier: TrackingNotifier, session: AsyncSession
) -> OrderService:
    """Connect the order service to its data sources.

    Args:
        settings: Settings with the limit on the orders of a demonstration.
        notifier: The application's shared notifier.
        session: Database session for this unit of work.

    Returns:
        A service ready to use.
    """
    return OrderService(
        session,
        OrderRepository(session),
        DemoScopeRepository(session),
        notifier,
        settings.demo_max_orders,
    )


# Builds the order controller for one request.
def get_order_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> OrderController:
    """Connect repository, service and controller to the request's session.

    Args:
        request: The current request, used to reach the shared objects.
        session: Database session of this request.

    Returns:
        A controller ready to handle the request.
    """
    state = request.app.state
    return OrderController(
        create_order_service(state.settings, state.tracking_notifier, session)
    )
