"""Creation and verification of authentication tokens (JWT)."""

import uuid
from dataclasses import dataclass
from enum import StrEnum

import jwt
from pydantic import SecretStr

from app.exceptions.auth import AuthenticationError

# HMAC-SHA256: the same secret signs and verifies, which suits one backend.
_ALGORITHM = "HS256"


# Lists who can use the API.
class ActorRole(StrEnum):
    """Kind of actor. It decides which actions are allowed."""

    CUSTOMER = "CUSTOMER"
    RESTAURANT = "RESTAURANT"
    RIDER = "RIDER"


# Identifies the caller of a request.
@dataclass(frozen=True)
class Actor:
    """An actor as described by their token.

    Attributes:
        id: Primary key in the table that belongs to the role.
        role: Kind of actor.
    """

    id: uuid.UUID
    role: ActorRole


# Describes a token that was checked.
@dataclass(frozen=True)
class VerifiedToken:
    """Who sent a token, and until when it is valid.

    Attributes:
        actor: The actor the token was issued for.
        expires_at: Unix time at which the token ends. Only responses that stay
            open for long need it.
    """

    actor: Actor
    expires_at: float


# Issues a token that proves an actor's identity.
def create_access_token(
    actor: Actor, secret: SecretStr, lifetime_seconds: int, current_time: float
) -> str:
    """Create a signed token.

    The content is signed, not encrypted: everyone can read it, but nobody can
    change it unnoticed. It must therefore never contain anything secret.

    Args:
        actor: Actor the token is for.
        secret: Token signing secret.
        lifetime_seconds: How long the token stays valid.
        current_time: Current Unix time. Passed in so tests can control it.

    Returns:
        The token as ``header.payload.signature``.
    """
    issued_at = int(current_time)
    claims = {
        "sub": str(actor.id),
        "role": actor.role.value,
        "iat": issued_at,
        "exp": issued_at + lifetime_seconds,
    }
    return jwt.encode(claims, secret.get_secret_value(), algorithm=_ALGORITHM)


# Checks a token and reads everything we need from it.
def verify_access_token(token: str, secret: SecretStr) -> VerifiedToken:
    """Check a token and read the actor and the expiration time from it.

    Args:
        token: Token sent by the caller.
        secret: Token signing secret.

    Returns:
        The content of the token.

    Raises:
        AuthenticationError: If the token was not signed by us, was changed,
            has expired or lacks a required claim.
    """
    try:
        claims = jwt.decode(
            token,
            secret.get_secret_value(),
            # Fixed here and never read from the token. Otherwise an attacker
            # could choose "none" and send a token without a signature.
            algorithms=[_ALGORITHM],
            # A token without "exp" would otherwise be valid forever.
            options={"require": ["sub", "role", "iat", "exp"]},
        )
        return VerifiedToken(
            actor=Actor(id=uuid.UUID(claims["sub"]), role=ActorRole(claims["role"])),
            expires_at=claims["exp"],
        )
    # Safe to reveal: the signature is checked before the expiration time.
    except jwt.ExpiredSignatureError:
        raise AuthenticationError("Token has expired") from None
    # ValueError: a correctly signed token with an unknown role or a bad UUID.
    except (jwt.InvalidTokenError, ValueError):
        raise AuthenticationError from None
