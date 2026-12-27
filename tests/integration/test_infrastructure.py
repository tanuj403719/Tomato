"""Tests against the real PostgreSQL and Redis containers."""

import asyncio
from typing import Annotated

import pytest
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.postgres import create_postgres_engine, create_session_factory
from app.dependencies.database import get_db_session
from app.main import create_app
from tests.helpers import open_client, open_started_client
from tests.integration.network import open_proxy
from tests.integration.workers import through_proxy

pytestmark = pytest.mark.integration

DbSession = Annotated[AsyncSession, Depends(get_db_session)]


# Checks readiness with real connections.
async def test_health_with_real_dependencies() -> None:
    """GET /health returns HTTP 200 using the configured databases."""
    async with open_started_client(create_app()) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "dependencies": {"postgres": "up", "redis": "up"},
    }


# Checks that the session dependency undoes work after an error.
async def test_session_rolls_back_when_request_fails() -> None:
    """Changes made before an unhandled error are not kept."""
    # A single connection guarantees that both requests share it. Temporary
    # tables belong to one connection, so this also leaves no trace behind.
    app = create_app(Settings(db_pool_size=1, db_max_overflow=0))

    # Changes the database and then fails before committing.
    @app.post("/test-failing-write")
    async def failing_write(session: DbSession) -> None:
        """Create a temporary table and raise an error.

        Args:
            session: Database session under test.

        Raises:
            RuntimeError: Always.
        """
        await session.execute(text("CREATE TEMPORARY TABLE rollback_probe (id int)"))
        raise RuntimeError("request failed")

    # Reports whether the table from the failed request still exists.
    @app.get("/test-table-exists")
    async def table_exists(session: DbSession) -> bool:
        """Look for the temporary table.

        Args:
            session: Database session under test.

        Returns:
            True if the table exists.
        """
        query = text("SELECT to_regclass('pg_temp.rollback_probe') IS NOT NULL")
        return bool(await session.scalar(query))

    async with app.router.lifespan_context(app), open_client(app) as client:
        with pytest.raises(RuntimeError, match="request failed"):
            await client.post("/test-failing-write")
        response = await client.get("/test-table-exists")

    assert response.json() is False


# Checks that a time limit really ends a transaction.
async def test_frozen_database_cannot_block_forever() -> None:
    """The moment of the freeze does not matter, not even during a ROLLBACK.

    Without a limit for single commands, about a third of these waits never end.
    """
    settings = Settings(db_command_timeout_seconds=1)
    address = make_url(settings.database_url.get_secret_value())

    # Works with the database until it freezes.
    async def use_until_frozen(seconds: float) -> None:
        """Run short transactions, freeze the network, and expect an end.

        Args:
            seconds: Time until the freeze.
        """
        async with open_proxy(address.host or "", address.port or 5432) as proxy:
            engine = create_postgres_engine(
                settings.model_copy(
                    update={
                        "database_url": through_proxy(settings.database_url, proxy.port)
                    }
                )
            )
            new_session = create_session_factory(engine)

            # Repeats a transaction that changes nothing.
            async def work() -> None:
                """Run until the time limit ends one of the transactions."""
                while True:
                    async with asyncio.timeout(1), new_session.begin() as session:
                        await session.execute(text("SELECT 1"))

            task = asyncio.create_task(work())
            await asyncio.sleep(seconds)
            proxy.freeze()
            done, _ = await asyncio.wait([task], timeout=8)
            # Also frees a wait that would never end, so that the test can fail.
            await proxy.stop()
            await asyncio.wait([task])
            await engine.dispose()
        assert done
        assert isinstance(task.exception(), TimeoutError)

    # Different moments, because only some of them were dangerous.
    await asyncio.gather(
        *(use_until_frozen(0.15 + number * 0.013) for number in range(24))
    )
