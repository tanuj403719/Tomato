"""Handling of evaluator requests."""

from app.schemas.eval import CreateActorsRequest, CreateActorsResponse
from app.services.eval import EvalService


# Turns evaluator requests into calls to the evaluator service.
class EvalController:
    """Handles requests for test actors."""

    # Stores the service.
    def __init__(self, service: EvalService) -> None:
        """Create the controller.

        Args:
            service: Service that creates actors.
        """
        self._service = service

    # Handles one request for actors.
    async def create_actors(self, request: CreateActorsRequest) -> CreateActorsResponse:
        """Create a batch of actors.

        Args:
            request: Validated request body.

        Returns:
            The created actors with their tokens.
        """
        return await self._service.create_actors(request)
