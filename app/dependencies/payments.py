"""FastAPI dependency that assembles the payment layers."""

from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.payments import PaymentController
from app.core.config import Settings
from app.dependencies.database import get_db_session
from app.repositories.payments import PaymentRepository
from app.services.payments import PaymentService


# Builds the payment controller for one request.
def get_payment_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> PaymentController:
    """Connect repository, service and controller to the request's session.

    A session borrows a database connection only when it runs its first query,
    so requests with a bad signature never use one.

    Args:
        request: The current request, used to reach the shared objects.
        session: Database session of this request.

    Returns:
        A controller ready to handle the request.
    """
    settings: Settings = request.app.state.settings
    service = PaymentService(
        session,
        PaymentRepository(session),
        request.app.state.tracking_notifier,
        timedelta(seconds=settings.restaurant_acceptance_timeout_seconds),
    )
    return PaymentController(
        service,
        settings.payment_webhook_secret,
        settings.payment_webhook_tolerance_seconds,
    )
