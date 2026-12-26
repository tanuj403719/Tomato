"""Helpers that create, migrate and remove temporary test databases."""

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic.config import Config
from sqlalchemy import URL, make_url, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

ALEMBIC_INI = Path(__file__).parents[2] / "alembic.ini"


# Runs one statement that PostgreSQL does not allow inside a transaction.
async def _execute_outside_transaction(url: URL, statement: str) -> None:
    """Execute a statement such as CREATE DATABASE.

    Args:
        url: Database to connect to.
        statement: SQL to execute.
    """
    engine = create_async_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


# Provides an empty database that exists only while the block runs.
@contextmanager
def temporary_database() -> Iterator[URL]:
    """Create a uniquely named database and drop it afterwards.

    The random name means the database cannot already exist, so nothing other
    than what was created here is ever dropped.

    Yields:
        Connection URL of the empty database.
    """
    # Same server as development, but connected to PostgreSQL's own
    # maintenance database rather than to the development database.
    server_url = make_url(get_settings().database_url.get_secret_value()).set(
        database="postgres"
    )
    name = f"tomato_live_test_{uuid.uuid4().hex[:12]}"
    asyncio.run(_execute_outside_transaction(server_url, f"CREATE DATABASE {name}"))
    try:
        yield server_url.set(database=name)
    finally:
        # FORCE closes connections a failed test may have left open.
        asyncio.run(
            _execute_outside_transaction(
                server_url, f"DROP DATABASE {name} WITH (FORCE)"
            )
        )


# Prepares Alembic to work on a chosen database.
def alembic_config(url: URL) -> Config:
    """Create an Alembic configuration for a test database.

    Args:
        url: Database that Alembic commands should use.

    Returns:
        Configuration to pass to ``alembic.command`` functions.
    """
    config = Config(ALEMBIC_INI)
    config.attributes["database_url"] = url.render_as_string(hide_password=False)
    return config


# Identifies which database rule rejected a change.
def violated_constraint(error: IntegrityError) -> str | None:
    """Return the name of the constraint behind an integrity error.

    Args:
        error: Error raised by SQLAlchemy.

    Returns:
        The constraint or unique index name, or None if PostgreSQL gave none.
    """
    # SQLAlchemy wraps its own error around asyncpg's, which has the name.
    return getattr(error.orig.__cause__, "constraint_name", None)


# Waits until PostgreSQL reports transactions blocked by another.
async def wait_until_blocked(engine: AsyncEngine, count: int = 1) -> None:
    """Return once enough connections to the test database wait for a lock.

    Args:
        engine: Engine connected to the test database.
        count: How many connections must be waiting.

    Raises:
        TimeoutError: If fewer are blocked after five seconds.
    """
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(5), engine.connect() as connection:
        while await connection.scalar(query) < count:
            # End the transaction: PostgreSQL shows one fixed snapshot of
            # activity within a transaction.
            await connection.rollback()
            await asyncio.sleep(0.01)
