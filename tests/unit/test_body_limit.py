"""Tests of the limit on the size of a request. No database is needed for them."""

import json
from collections.abc import AsyncIterator

import pytest

from app.core.config import Settings
from app.main import create_app
from tests.helpers import open_started_client

WEBHOOK_PATH = "/api/payments/webhook"
LIMIT = 65_536


# Checks a client that names the size.
@pytest.mark.parametrize("path", [WEBHOOK_PATH, "/api/eval/actors"])
async def test_an_announced_large_body_is_refused(
    unreachable_settings: Settings, path: str
) -> None:
    """The answer is 413, also at endpoints that need no login."""
    app = create_app(unreachable_settings.model_copy(update={"eval_api_enabled": True}))
    async with open_started_client(app) as client:
        response = await client.post(path, content=b"x" * (LIMIT + 1))

    assert response.status_code == 413


# Checks a client that does not name the size.
async def test_a_large_body_is_not_read_to_its_end(
    unreachable_settings: Settings,
) -> None:
    """With an unknown size, reading stops as soon as there is too much."""
    sent = 0

    # Sends up to 100 MB in small pieces, which is called chunked.
    async def send() -> AsyncIterator[bytes]:
        """Produce pieces of 8 KB, and count those that somebody has read."""
        nonlocal sent
        for _ in range(12_800):
            sent += 8192
            yield b"x" * 8192

    async with open_started_client(create_app(unreachable_settings)) as client:
        response = await client.post(WEBHOOK_PATH, content=send())

    assert response.status_code == 413
    assert sent <= LIMIT + 2 * 8192


# Checks that nobody is refused by mistake.
async def test_a_body_of_the_largest_size_is_read(
    unreachable_settings: Settings,
) -> None:
    """At the limit, the request is handled: its signature is missing here."""
    async with open_started_client(create_app(unreachable_settings)) as client:
        response = await client.post(WEBHOOK_PATH, content=b"x" * LIMIT)

    assert response.status_code == 401


# Checks the value from the settings.
async def test_the_limit_can_be_changed(unreachable_settings: Settings) -> None:
    """MAX_REQUEST_BODY_BYTES is what counts."""
    settings = unreachable_settings.model_copy(update={"max_request_body_bytes": 1024})
    body = json.dumps({"text": "x" * 1024}).encode()
    async with open_started_client(create_app(settings)) as client:
        response = await client.post(WEBHOOK_PATH, content=body)

    assert response.status_code == 413
