"""Assembly of the order layers."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.orders import OrderController
from app.dependencies.database import get_db_session
from app.repositories.orders import OrderRepository
from app.services.orders import OrderService
from app.services.tracking_notifier import TrackingNotifier


# Builds the order service, also for code with a session of its own.
def create_order_service(
    notifier: TrackingNotifier, session: AsyncSession
) -> OrderService:
    """Connect the order service to its data sources.

    Args:
        notifier: The application's shared notifier.
        session: Database session for this unit of work.

    Returns:
        A service ready to use.
    """
    return OrderService(session, OrderRepository(session), notifier)


# Builds the order controller for one request.
def get_order_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> OrderController:
    """Connect repository, service and controller to the request's session.

    Args:
        request: The current request, used to reach the notifier.
        session: Database session of this request.

    Returns:
        A controller ready to handle the request.
    """
    return OrderController(
        create_order_service(request.app.state.tracking_notifier, session)
    )
