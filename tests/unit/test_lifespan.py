"""Tests of startup, shutdown and real connection failures."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr

from app import main
from app.core.config import Settings
from app.main import create_app
from tests.helpers import open_started_client


# Checks the application's behaviour while its databases refuse connections.
async def test_app_starts_while_databases_are_unreachable(
    unreachable_settings: Settings,
) -> None:
    """The app starts, reports 503 on /health and 200 on /health/live."""
    async with open_started_client(create_app(unreachable_settings)) as client:
        health = await client.get("/health")
        liveness = await client.get("/health/live")

    assert health.status_code == 503
    assert health.json()["dependencies"] == {"postgres": "down", "redis": "down"}
    assert liveness.status_code == 200


# Checks that a server which never answers cannot block the health endpoint.
async def test_health_is_bounded_when_databases_never_reply(
    unreachable_settings: Settings,
) -> None:
    """GET /health answers 503 quickly when connections hang."""
    release = asyncio.Event()

    # Accepts a connection but stays silent, like a frozen database.
    async def stay_silent(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Hold a connection open without replying until the test ends.

        Args:
            _reader: Incoming data, ignored.
            writer: Connection to close at the end.
        """
        await release.wait()
        writer.close()

    server = await asyncio.start_server(stay_silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    settings = unreachable_settings.model_copy(
        update={
            "database_url": SecretStr(
                f"postgresql+asyncpg://user:fake-secret@127.0.0.1:{port}/db"
            ),
            "redis_url": SecretStr(f"redis://:fake-secret@127.0.0.1:{port}/0"),
            "health_check_timeout_seconds": 0.3,
        }
    )

    try:
        async with open_started_client(create_app(settings)) as client:
            # Well below the 5 second connection timeouts, so passing proves
            # that the health check limit is the one that applied.
            async with asyncio.timeout(2):
                response = await client.get("/health")
    finally:
        release.set()
        server.close()

    assert response.status_code == 503
    assert response.json()["dependencies"] == {"postgres": "down", "redis": "down"}


# Checks cleanup when startup fails after the engine was created.
async def test_engine_is_disposed_when_startup_fails(
    unreachable_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure while creating Redis still disposes of the engine."""
    engine = Mock(dispose=AsyncMock())
    monkeypatch.setattr(main, "create_postgres_engine", Mock(return_value=engine))
    monkeypatch.setattr(
        main, "create_redis_client", Mock(side_effect=RuntimeError("startup failed"))
    )

    with pytest.raises(RuntimeError, match="startup failed"):
        async with open_started_client(create_app(unreachable_settings)):
            pass

    engine.dispose.assert_awaited_once()
