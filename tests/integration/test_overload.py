"""Tests of the API when PostgreSQL is missing, or when all connections are in use."""

import asyncio
import logging
import time
import uuid

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.core.config import Settings
from app.core.security import ActorRole
from app.exceptions.handlers import handle_database_error
from app.main import create_app
from tests.helpers import open_started_client
from tests.integration.order_api import make_actor

pytestmark = pytest.mark.integration

UNAVAILABLE = {"detail": "Service temporarily unavailable, please try again"}


# Sends the most frequent request that needs PostgreSQL.
async def list_offers(client: AsyncClient) -> tuple[int, object]:
    """Ask for the offers of a rider who has none.

    Args:
        client: Client for the application under test.

    Returns:
        Status and body of the answer.
    """
    rider = make_actor(ActorRole.RIDER, str(uuid.uuid4()))
    response = await client.get(f"/api/riders/{rider.id}/offers", headers=rider.headers)
    return response.status_code, response.json()


# Checks what happens when more requests arrive than connections exist.
async def test_waiting_too_long_for_a_connection_gives_503(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """Every request is refused in time, and all works again afterwards."""
    small = settings.model_copy(
        update={
            "db_pool_size": 1,
            "db_max_overflow": 0,
            "db_pool_timeout_seconds": 0.2,
        }
    )
    app = create_app(small)
    # create_app() configures logging, which removes the handler of pytest.
    logging.getLogger().addHandler(caplog.handler)
    async with open_started_client(app) as client:
        async with app.state.session_factory() as session:
            # Occupies the only connection.
            await session.execute(text("SELECT 1"))
            started_at = time.monotonic()
            with caplog.at_level(logging.WARNING):
                answers = await asyncio.gather(*(list_offers(client) for _ in range(5)))
            assert time.monotonic() - started_at < 2
        assert answers == [(503, UNAVAILABLE)] * 5
        # One line per request instead of a traceback.
        records = [r for r in caplog.records if r.message == "PostgreSQL unavailable"]
        assert len(records) == 5
        assert all(record.exc_info is None for record in records)

        # Nobody who gave up has kept a connection.
        answers = await asyncio.gather(*(list_offers(client) for _ in range(5)))
        assert answers == [(200, [])] * 5
        pool = app.state.session_factory.kw["bind"].pool
        assert pool.checkedout() == 0


# Checks an outage of the server itself.
async def test_unreachable_database_gives_503(
    settings: Settings, unused_tcp_port: int
) -> None:
    """The answer contains no address and no credentials."""
    url = f"postgresql+asyncpg://user:secret@127.0.0.1:{unused_tcp_port}/db"
    broken = settings.model_copy(update={"database_url": SecretStr(url)})
    async with open_started_client(create_app(broken)) as client:
        assert await list_offers(client) == (503, UNAVAILABLE)


# Checks that real mistakes are not hidden.
async def test_mistakes_in_our_queries_are_not_called_an_outage() -> None:
    """Wrong SQL must still cause a 500 with a traceback in the log."""
    error = ProgrammingError("SELECT nonsense", {}, Exception("no such column"))
    with pytest.raises(ProgrammingError):
        await handle_database_error(None, error)
