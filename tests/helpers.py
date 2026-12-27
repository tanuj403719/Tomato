"""Helpers shared by unit and integration tests."""

import hashlib
import hmac
import math
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.schemas.common import Location


# Opens an HTTP client that calls the application directly in memory.
@asynccontextmanager
async def open_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Open a test client without starting a server or the app's lifespan.

    Args:
        app: The application to call.

    Yields:
        A client whose requests go straight to the application.
    """
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


# Opens a client for an application whose startup code has run.
@asynccontextmanager
async def open_started_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Run the app's startup, yield a client, then run its shutdown.

    HTTPX does not run the lifespan by itself, so it is entered explicitly.

    Args:
        app: The application to start and call.

    Yields:
        A client for the started application.
    """
    async with app.router.lifespan_context(app), open_client(app) as client:
        yield client


# Signs a webhook body the way the payment sender does.
def sign_webhook(raw_body: bytes, secret: str, timestamp: int | None = None) -> str:
    """Create an ``X-Signature`` header value.

    This deliberately does not use the application's own signing code, so a
    mistake there cannot go unnoticed.

    Args:
        raw_body: Exact bytes that will be sent.
        secret: Signing secret.
        timestamp: Unix time to sign; the current time when omitted.

    Returns:
        The header value.
    """
    signed_at = int(time.time()) if timestamp is None else timestamp
    message = f"{signed_at}.".encode() + raw_body
    signature = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return f"t={signed_at},v1={signature}"


# Measures the distance between two points on the globe.
def distance_km(first: Location, second: Location) -> float:
    """Return the great-circle distance using the haversine formula.

    Args:
        first: One point.
        second: Another point.
    """
    lat1, lng1, lat2, lng2 = map(
        math.radians, (first.lat, first.lng, second.lat, second.lng)
    )
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(a))
