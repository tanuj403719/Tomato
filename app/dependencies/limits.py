"""FastAPI dependencies that refuse requests which arrive too quickly.

They stand at the routes and not in the services, so a refused request ends before the
real work begins.

Each one also returns the rider, so a route needs no second dependency beside it.
FastAPI walks through all the checks behind a dependency every time it meets one, even
if it knows the answer already. For the most frequent request, that is measurable.
"""

from typing import Annotated

from fastapi import Depends, Request

from app.core.security import Actor, ActorRole
from app.dependencies.auth import require_role
from app.services.demo_limits import DemoLimits

# The caller, if they are a rider. Everybody else is refused.
_Rider = Annotated[Actor, Depends(require_role(ActorRole.RIDER))]


# Limits how often a rider reports a position.
async def limit_locations(request: Request, rider: _Rider) -> Actor:
    """Count one position of a rider.

    Args:
        request: The current request, used to reach the shared limits.
        rider: The authenticated rider.

    Returns:
        The same rider.
    """
    limits: DemoLimits = request.app.state.demo_limits
    limits.count_location(rider)
    return rider


# Limits how often a rider tries to accept.
async def limit_acceptances(request: Request, rider: _Rider) -> Actor:
    """Count one acceptance of a rider.

    Args:
        request: The current request, used to reach the shared limits.
        rider: The authenticated rider.

    Returns:
        The same rider.
    """
    limits: DemoLimits = request.app.state.demo_limits
    limits.count_acceptance(rider)
    return rider
