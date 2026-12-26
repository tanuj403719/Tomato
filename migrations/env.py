"""Alembic environment: connects migrations to our models and settings.

Alembic runs this file for every command that needs the models or a database.
"""

import asyncio
import logging

from alembic import context
from sqlalchemy import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

# Importing the package registers every model in Base.metadata.
import app.models  # noqa: F401
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.base import Base

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("migrations")

# Tests supply the URL of their own temporary database here. Everything else
# uses the database from the application settings.
database_url = make_url(
    context.config.attributes.get("database_url")
    or settings.database_url.get_secret_value()
)

# Name the target before touching it, without the user name or password.
logger.info(
    "Migration target",
    extra={
        "host": database_url.host,
        "port": database_url.port,
        "database": database_url.database,
    },
)


# Runs the requested migrations over an open connection.
def run_migrations(connection: Connection) -> None:
    """Run migrations in a single transaction.

    PostgreSQL can roll back table changes, so a migration that fails halfway
    leaves the database as it was.

    Args:
        connection: Connection to the database being migrated.
    """
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        # Also detect changed column defaults, not only changed columns.
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


# Connects to the database and runs the migrations.
async def run_online() -> None:
    """Open a temporary connection, migrate, and close it.

    Alembic itself is synchronous. ``run_sync`` lets it use our asynchronous
    driver, so no second PostgreSQL driver is needed.
    """
    # NullPool: a short command needs one connection, not a pool.
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


# Prints the SQL of the migrations instead of executing it.
def run_offline() -> None:
    """Write migration SQL to the terminal, for the ``--sql`` option."""
    context.configure(
        url=database_url, target_metadata=Base.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
