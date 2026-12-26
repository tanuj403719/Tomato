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

# Reads "Authorization: Bearer <token>" and adds the Authorize button to
# Swagger UI. auto_error=False lets us answer in our own error format.
_bearer_scheme = HTTPBearer(
    auto_error=False, description="Token returned by POST /api/eval/actors"
)


# Checks the token of the caller.
async def get_verified_token(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
) -> VerifiedToken:
    """Return the content of the token that was sent.

    This does not use the database. Whether the actor still exists is checked
    where it matters, inside the transaction that depends on it.

    Args:
        request: The current request, used to reach the settings.
        credentials: Content of the ``Authorization`` header, or None if it is
            missing or not a bearer token.

    Returns:
        The authenticated actor and the end of the token.

    Raises:
        AuthenticationError: If the token is missing or not valid.
    """
    if credentials is None:
        raise AuthenticationError("Missing bearer token")
    settings: Settings = request.app.state.settings
    return verify_access_token(credentials.credentials, settings.jwt_secret)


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
def require_role(role: ActorRole) -> Callable[[Actor], Awaitable[Actor]]:
    """Create a dependency that accepts only one role.

    Usage: ``Annotated[Actor, Depends(require_role(ActorRole.CUSTOMER))]``.

    Args:
        role: Role the caller must have.

    Returns:
        A dependency for a route.
    """

    # Runs for each request to a route that uses the dependency.
    async def check_role(actor: Annotated[Actor, Depends(get_current_actor)]) -> Actor:
        """Return the caller if their role is the required one.

        Args:
            actor: The authenticated caller.

        Returns:
            The same actor.

        Raises:
            PermissionDeniedError: If the caller has another role.
        """
        if actor.role is not role:
            raise PermissionDeniedError
        return actor

    return check_role
