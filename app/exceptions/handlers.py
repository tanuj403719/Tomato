"""Translation of application errors into HTTP responses."""

import logging

import asyncpg
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.db.postgres import is_postgres_outage
from app.exceptions.auth import AuthenticationError, PermissionDeniedError
from app.exceptions.base import ApplicationError, RateLimitError
from app.exceptions.demo import (
    DemoFullError,
    DemoHeaderMissingError,
    DemoRateLimitError,
    DemoScopeError,
    DemoSessionRequiredError,
    InvalidAccessCodeError,
)
from app.exceptions.limits import (
    DemoOrderQuotaError,
    TooManyRequestsError,
    TooManyStreamsError,
)
from app.exceptions.offers import (
    AcceptanceUnavailableError,
    OfferAccessDeniedError,
    OfferClosedError,
    OfferExpiredError,
    OfferNotFoundError,
    OrderAlreadyAssignedError,
    OrderNotDispatchableError,
    RiderCapacityFullError,
    RiderOfflineError,
    RiderUnavailableError,
)
from app.exceptions.operations import (
    InvalidOperatorCodeError,
    OperatorRateLimitError,
    OperatorSignInRequiredError,
)
from app.exceptions.orders import (
    AcceptanceExpiredError,
    IdempotencyConflictError,
    InvalidCursorError,
    InvalidStatusTransitionError,
    OrderAccessDeniedError,
    OrderNotFoundError,
    OrderNotPaidError,
    RestaurantNotFoundError,
)
from app.exceptions.payments import (
    AmountMismatchError,
    EventConflictError,
    InvalidPayloadError,
    InvalidSignatureError,
    MalformedJsonError,
    OrderNotPayableError,
)
from app.exceptions.riders import RiderAccessDeniedError, RiderNotFoundError
from app.exceptions.tracking import TrackingUnavailableError

logger = logging.getLogger(__name__)

ERROR_STATUS_CODES: dict[type[ApplicationError], int] = {
    # Authentication and authorization
    AuthenticationError: status.HTTP_401_UNAUTHORIZED,
    PermissionDeniedError: status.HTTP_403_FORBIDDEN,
    # Orders
    RestaurantNotFoundError: status.HTTP_404_NOT_FOUND,
    OrderNotFoundError: status.HTTP_404_NOT_FOUND,
    OrderAccessDeniedError: status.HTTP_403_FORBIDDEN,
    InvalidCursorError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    IdempotencyConflictError: status.HTTP_409_CONFLICT,
    InvalidStatusTransitionError: status.HTTP_409_CONFLICT,
    OrderNotPaidError: status.HTTP_409_CONFLICT,
    AcceptanceExpiredError: status.HTTP_409_CONFLICT,
    # Riders
    RiderNotFoundError: status.HTTP_404_NOT_FOUND,
    RiderAccessDeniedError: status.HTTP_403_FORBIDDEN,
    # Accepting offers
    OfferNotFoundError: status.HTTP_404_NOT_FOUND,
    OfferAccessDeniedError: status.HTTP_403_FORBIDDEN,
    OfferExpiredError: status.HTTP_409_CONFLICT,
    OfferClosedError: status.HTTP_409_CONFLICT,
    OrderAlreadyAssignedError: status.HTTP_409_CONFLICT,
    OrderNotDispatchableError: status.HTTP_409_CONFLICT,
    RiderOfflineError: status.HTTP_409_CONFLICT,
    RiderUnavailableError: status.HTTP_409_CONFLICT,
    RiderCapacityFullError: status.HTTP_409_CONFLICT,
    AcceptanceUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
    # Tracking
    TrackingUnavailableError: status.HTTP_503_SERVICE_UNAVAILABLE,
    # Demonstration
    InvalidAccessCodeError: status.HTTP_403_FORBIDDEN,
    DemoSessionRequiredError: status.HTTP_401_UNAUTHORIZED,
    DemoHeaderMissingError: status.HTTP_403_FORBIDDEN,
    DemoScopeError: status.HTTP_403_FORBIDDEN,
    DemoRateLimitError: status.HTTP_429_TOO_MANY_REQUESTS,
    DemoFullError: status.HTTP_503_SERVICE_UNAVAILABLE,
    TooManyRequestsError: status.HTTP_429_TOO_MANY_REQUESTS,
    DemoOrderQuotaError: status.HTTP_429_TOO_MANY_REQUESTS,
    TooManyStreamsError: status.HTTP_429_TOO_MANY_REQUESTS,
    # Operators
    OperatorSignInRequiredError: status.HTTP_401_UNAUTHORIZED,
    InvalidOperatorCodeError: status.HTTP_403_FORBIDDEN,
    OperatorRateLimitError: status.HTTP_429_TOO_MANY_REQUESTS,
    # Payment webhook
    InvalidSignatureError: status.HTTP_401_UNAUTHORIZED,
    MalformedJsonError: status.HTTP_400_BAD_REQUEST,
    InvalidPayloadError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AmountMismatchError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    EventConflictError: status.HTTP_409_CONFLICT,
    OrderNotPayableError: status.HTTP_409_CONFLICT,
}


# Converts one of our own errors into a JSON response.
async def handle_application_error(
    _request: Request, error: ApplicationError
) -> JSONResponse:
    """Build the response for a rejected request.

    Args:
        _request: The request that failed. FastAPI always passes it.
        error: The reason for the rejection.

    Returns:
        A response in FastAPI's usual ``{"detail": ...}`` format.
    """
    headers = {}
    # HTTP requires a 401 to name the expected kind of credentials. Webhook
    # signatures and cookies are not a standard kind, so only tokens are announced.
    if isinstance(error, AuthenticationError):
        headers["WWW-Authenticate"] = "Bearer"
    if isinstance(error, RateLimitError):
        headers["Retry-After"] = str(error.retry_after_seconds)
    return JSONResponse(
        status_code=ERROR_STATUS_CODES[type(error)],
        content={"detail": error.message},
        headers=headers,
    )


# Converts a request with invalid fields into a JSON response.
async def handle_validation_error(
    _request: Request, error: RequestValidationError
) -> JSONResponse:
    """Report which fields are invalid, without repeating their values.

    FastAPI's own version includes each rejected value. That repeats personal
    data such as addresses, and it crashes on values that JSON cannot
    represent, such as NaN.

    Args:
        _request: The request that failed. FastAPI always passes it.
        error: Every problem found in the request.

    Returns:
        A 422 response in FastAPI's usual format.
    """
    problems = [
        {"type": item["type"], "loc": item["loc"], "msg": item["msg"]}
        for item in error.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": problems},
    )


# Converts a failed Redis command into a JSON response.
async def handle_redis_error(_request: Request, error: RedisError) -> JSONResponse:
    """Report that Redis is unavailable, so the caller can try again.

    After a timeout we cannot know whether Redis still applied the command.
    An operation may therefore only rely on this answer if repeating it is
    harmless, as it is for a location update.

    Args:
        _request: The request that failed. FastAPI always passes it.
        error: Any Redis error, such as a refused connection or a timeout.

    Returns:
        A 503 response without details about our infrastructure.
    """
    # Only the type: the message may contain the address of the server.
    logger.warning("Redis unavailable", extra={"error_type": type(error).__name__})
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Service temporarily unavailable, please try again"},
    )


# Converts an unusable database into a JSON response.
async def handle_database_error(_request: Request, error: Exception) -> JSONResponse:
    """Report that PostgreSQL is down or overloaded, so the caller can try again.

    Under overload, requests wait for one of the few connections. Whoever gets none in
    time ends here. One line in the log is enough then: a traceback per request would
    cost the time that is missing already.

    Args:
        _request: The request that failed. FastAPI always passes it.
        error: Any error of the database or the network.

    Returns:
        A 503 response without details about our infrastructure.

    Raises:
        Exception: The same error, if it is a mistake in our code. It becomes a 500
            with a traceback in the log.
    """
    if not is_postgres_outage(error):
        raise error
    logger.warning("PostgreSQL unavailable", extra={"error_type": type(error).__name__})
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Service temporarily unavailable, please try again"},
    )


# Connects the error handlers to an application.
def register_exception_handlers(app: FastAPI) -> None:
    """Register every application error handler.

    Args:
        app: The application to configure.
    """
    app.add_exception_handler(ApplicationError, handle_application_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(RedisError, handle_redis_error)
    # Connections fail with errors of all three: the operating system, asyncpg and
    # SQLAlchemy, whose own errors include the wait for a free connection.
    for error_type in (OSError, asyncpg.PostgresError, SQLAlchemyError):
        app.add_exception_handler(error_type, handle_database_error)
