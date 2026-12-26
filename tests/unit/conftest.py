"""Fixtures for tests that need no running infrastructure."""

import socket

import pytest

from app.core.config import Settings


# Finds a local port on which nothing is listening.
@pytest.fixture
def closed_port() -> int:
    """Return a port that refuses connections.

    Returns:
        A port number that was free a moment ago.
    """
    with socket.socket() as probe:
        # Port 0 asks the operating system to pick any free port.
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# Builds settings that point at databases which do not exist.
@pytest.fixture
def unreachable_settings(closed_port: int) -> Settings:
    """Return settings whose PostgreSQL and Redis refuse connections.

    Args:
        closed_port: Port on which nothing is listening.

    Returns:
        Settings containing recognisable fake credentials.
    """
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=f"postgresql+asyncpg://user:fake-secret@127.0.0.1:{closed_port}/db",
        redis_url=f"redis://:fake-secret@127.0.0.1:{closed_port}/0",
        payment_webhook_secret="fake-secret",
        jwt_secret="fake-secret-for-tokens-0123456789",
        health_check_timeout_seconds=1,
    )
