"""Evaluator endpoint. Only available when EVAL_API_ENABLED is true."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.controllers.eval import EvalController
from app.dependencies.eval import get_eval_controller
from app.schemas.eval import CreateActorsRequest, CreateActorsResponse

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


# Handles POST /api/eval/actors.
@router.post("/actors", status_code=status.HTTP_201_CREATED)
async def create_actors(
    body: CreateActorsRequest,
    controller: Annotated[EvalController, Depends(get_eval_controller)],
) -> CreateActorsResponse:
    """Create test riders, restaurants and customers with their tokens.

    This is a testing tool, not a registration API. Either every requested
    actor is created or none. Use a returned token as
    `Authorization: Bearer TOKEN`.
    """
    return await controller.create_actors(body)
