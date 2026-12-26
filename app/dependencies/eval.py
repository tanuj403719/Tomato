"""FastAPI dependency that assembles the evaluator layers."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.eval import EvalController
from app.core.config import Settings
from app.dependencies.database import get_db_session
from app.repositories.actors import ActorRepository
from app.services.eval import EvalService


# Builds the evaluator controller for one request.
def get_eval_controller(
    request: Request, session: Annotated[AsyncSession, Depends(get_db_session)]
) -> EvalController:
    """Connect repository, service and controller to the request's session.

    Args:
        request: The current request, used to reach the settings.
        session: Database session of this request.

    Returns:
        A controller ready to handle the request.
    """
    settings: Settings = request.app.state.settings
    service = EvalService(
        session,
        ActorRepository(session),
        settings.jwt_secret,
        settings.jwt_lifetime_seconds,
    )
    return EvalController(service)
