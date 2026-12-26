"""Tests of authentication tokens."""

import time
import uuid
from typing import Any

import jwt
import pytest
from pydantic import SecretStr

from app.core.security import (
    Actor,
    ActorRole,
    create_access_token,
    verify_access_token,
)
from app.exceptions.auth import AuthenticationError

# 64 bytes, so that it is also long enough for the HS512 case below.
SECRET = SecretStr("unit-test-secret-for-signing-tokens".ljust(64, "x"))
ACTOR = Actor(id=uuid.UUID(int=1), role=ActorRole.CUSTOMER)


# Builds a token directly with the library, to create ones we never issue.
def make_token(
    secret: str = SECRET.get_secret_value(),
    algorithm: str = "HS256",
    **overrides: Any,
) -> str:
    """Sign arbitrary claims.

    Args:
        secret: Signing secret.
        algorithm: Signing algorithm.
        **overrides: Claims that replace valid ones. None removes a claim.
    """
    now = int(time.time())
    claims = {"sub": str(ACTOR.id), "role": "CUSTOMER", "iat": now, "exp": now + 60}
    claims |= overrides
    claims = {name: value for name, value in claims.items() if value is not None}
    return jwt.encode(claims, secret, algorithm=algorithm)


# Checks that a token identifies the actor it was issued for.
@pytest.mark.parametrize("role", list(ActorRole))
def test_token_identifies_actor(role: ActorRole) -> None:
    """ID and role survive the round trip for every role."""
    actor = Actor(id=uuid.uuid4(), role=role)

    token = create_access_token(actor, SECRET, 60, time.time())

    assert verify_access_token(token, SECRET).actor == actor


# Checks that nothing unexpected is readable in a token.
def test_token_contains_only_the_documented_claims() -> None:
    """Tokens are not encrypted, so their content is public."""
    token = create_access_token(ACTOR, SECRET, 60, current_time=1000.9)

    claims = jwt.decode(token, options={"verify_signature": False})

    assert claims == {
        "sub": str(ACTOR.id),
        "role": "CUSTOMER",
        "iat": 1000,
        "exp": 1060,
    }


# Checks that old tokens stop working.
def test_expired_token_is_rejected() -> None:
    """A token issued an hour ago for one minute is refused."""
    token = create_access_token(ACTOR, SECRET, 60, time.time() - 3600)

    with pytest.raises(AuthenticationError, match="expired"):
        verify_access_token(token, SECRET)


# Checks everything else that must not be trusted.
@pytest.mark.parametrize(
    "defect",
    [
        pytest.param("", id="empty"),
        pytest.param("not-a-token", id="garbage"),
        pytest.param("a.b.c", id="three-parts"),
        pytest.param({"secret": "x" * 40}, id="other-secret"),
        pytest.param({"algorithm": "HS512"}, id="other-algorithm"),
        pytest.param({"secret": "", "algorithm": "none"}, id="unsigned"),
        pytest.param({"sub": None}, id="no-subject"),
        pytest.param({"role": None}, id="no-role"),
        pytest.param({"iat": None}, id="no-issue-time"),
        pytest.param({"exp": None}, id="no-expiration"),
        pytest.param({"sub": "42"}, id="subject-not-uuid"),
        pytest.param({"role": "ADMIN"}, id="unknown-role"),
    ],
)
def test_untrusted_token_is_rejected(defect: str | dict[str, Any]) -> None:
    """Every defect leads to the same answer."""
    # Created here, because a token from the start of a long test run has expired.
    token = make_token(**defect) if isinstance(defect, dict) else defect

    with pytest.raises(AuthenticationError) as error:
        verify_access_token(token, SECRET)

    assert error.value.message == "Invalid token"


# Checks that a customer cannot turn into a restaurant.
def test_changed_role_breaks_the_signature() -> None:
    """Replacing the payload of a valid token makes it invalid."""
    header, _, signature = make_token(role="CUSTOMER").split(".")
    _, other_payload, _ = make_token(role="RESTAURANT").split(".")

    with pytest.raises(AuthenticationError):
        verify_access_token(f"{header}.{other_payload}.{signature}", SECRET)
