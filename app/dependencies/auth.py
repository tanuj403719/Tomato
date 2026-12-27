"""FastAPI dependencies that identify the caller and check their role.

They are async although they never wait: FastAPI would run ordinary functions in
a separate thread, which takes longer than the work itself.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings
from app.core.security import Actor, ActorRole, VerifiedToken, verify_access_token
from app.exceptions.auth import AuthenticationError, PermissionDeniedError
from app.repositories.demo_scopes import DemoScopeRepository
from app.services.demo_limits import DemoLimits

# Reads "Authorization: Bearer <token>" and adds the Authorize button to
# Swagger UI. auto_error=False lets us answer in our own error format.
_bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Token of a customer, a restaurant or a rider. They come from "
    "POST /api/demo/session or, if it is switched on, POST /api/eval/actors",
)


# Checks the token of the caller.
async def get_verified_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
) -> VerifiedToken:
    """Return the content of the token that was sent.

    For ordinary actors, this does not use the database. Whether the actor still
    exists is checked where it matters, inside the transaction that depends on it.

    Tokens of a demonstration are looked at more closely. A signed token cannot be
    taken back, so without this check it would still work for some minutes after the
    visitor has ended the demonstration. How often they are used is limited too.

    Args:
        request: The current request, used to reach the settings.
        credentials: Content of the ``Authorization`` header, or None if it is
            missing or not a bearer token.

    Returns:
        The authenticated actor and the end of the token.

    Raises:
        AuthenticationError: If the token is missing or not valid, or if it belongs
            to a demonstration that is over.
        TooManyRequestsError: If a demonstration sends too many requests.
    """
    if credentials is None:
        raise AuthenticationError("Missing bearer token")
    settings: Settings = request.app.state.settings
    token = verify_access_token(credentials.credentials, settings.jwt_secret)
    demo_session_id = token.actor.demo_session_id
    if demo_session_id is not None:
        # Before the query, so that a flood of requests does not reach the database.
        limits: DemoLimits = request.app.state.demo_limits
        limits.count_request(demo_session_id)
        # A session of its own, so that the connection is returned at once. A stream
        # would otherwise keep it for as long as it is open.
        async with request.app.state.session_factory() as session:
            active = await DemoScopeRepository(session).find_active({demo_session_id})
        if not active:
            raise AuthenticationError("The demo session has ended")
    return token


# Authenticates the caller: who are you?
async def get_current_actor(
    token: Annotated[VerifiedToken, Depends(get_verified_token)],
) -> Actor:
    """Return the actor whose token was sent.

    FastAPI checks the token only once per request, even if several dependencies
    ask for it.

    Args:
        token: The verified token.

    Returns:
        The authenticated actor.
    """
    return token.actor


# Authorizes the caller: are you allowed to do this?
def require_role(*roles: ActorRole) -> Callable[[Actor], Awaitable[Actor]]:
    """Create a dependency that accepts only some roles.

    Usage: ``Annotated[Actor, Depends(require_role(ActorRole.CUSTOMER))]``.

    Args:
        *roles: Roles of which the caller must have one.

    Returns:
        A dependency for a route.
    """

    # Runs for each request to a route that uses the dependency.
    async def check_role(actor: Annotated[Actor, Depends(get_current_actor)]) -> Actor:
        """Return the caller if their role is one of the required ones.

        Args:
            actor: The authenticated caller.

        Returns:
            The same actor.

        Raises:
            PermissionDeniedError: If the caller has another role.
        """
        if actor.role not in roles:
            raise PermissionDeniedError
        return actor

    return check_role
