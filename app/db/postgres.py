"""Asynchronous PostgreSQL connectivity using SQLAlchemy and asyncpg."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from sqlalchemy import text
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    IntegrityError,
    ProgrammingError,
    SQLAlchemyError,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

# Codes with which PostgreSQL ends a transaction that may simply be repeated:
# serialization failure, deadlock, and lock not available.
_CONFLICT_CODES = {"40001", "40P01", "55P03"}


# Creates the engine that owns the PostgreSQL connection pool.
def create_postgres_engine(settings: Settings) -> AsyncEngine:
    """Create the application's database engine.

    No connection is opened here. The pool connects on first use, so this
    succeeds even while PostgreSQL is unavailable.

    Args:
        settings: Application settings with the URL and pool configuration.

    Returns:
        An asynchronous engine. The caller must dispose of it on shutdown.
    """
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_recycle=settings.db_pool_recycle_seconds,
        # Test a connection before lending it out, so connections that died
        # during a PostgreSQL restart are replaced instead of causing errors.
        pool_pre_ping=True,
        # Keep query values, such as phone numbers, out of logs and errors.
        hide_parameters=True,
        connect_args={
            "timeout": settings.db_connect_timeout_seconds,
            # A limit around a whole transaction is not enough. When it ends, the
            # driver still sends ROLLBACK, and if the network is frozen it would
            # wait for that answer forever.
            "command_timeout": settings.db_command_timeout_seconds,
        },
    )


# Creates the factory that produces one session per unit of work.
def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create a factory for database sessions.

    Args:
        engine: The engine whose connection pool the sessions will use.

    Returns:
        A callable that creates a new ``AsyncSession`` each time.
    """
    # By default, objects are marked stale after commit and reloaded on next
    # access. In async code that hidden query would fail, so it is disabled.
    return async_sessionmaker(engine, expire_on_commit=False)


# Opens a transaction that can only look.
@asynccontextmanager
async def read_only_transaction(session: AsyncSession) -> AsyncIterator[None]:
    """Run several queries that all see the same moment and cannot change anything.

    - REPEATABLE READ: all queries see the data as it was at the first one. Otherwise,
      an order could be delivered between two of them, and the numbers would contradict
      each other.
    - READ ONLY: PostgreSQL itself refuses every change. A mistake in the code for
      monitoring can therefore never damage an order.

    It takes no locks that anybody has to wait for.

    Args:
        session: Session without a running transaction.
    """
    async with session.begin():
        await session.connection(
            execution_options={
                "isolation_level": "REPEATABLE READ",
                "postgresql_readonly": True,
            }
        )
        yield


# Verifies that PostgreSQL accepts connections and answers queries.
async def check_postgres(engine: AsyncEngine) -> None:
    """Run ``SELECT 1`` against PostgreSQL.

    Args:
        engine: The engine to check.

    Returns:
        None. Returning normally means PostgreSQL is reachable.

    Raises:
        Exception: Any connection, authentication or query error.
    """
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


# Tells an unreachable database from a mistake in our code.
def is_postgres_outage(error: Exception) -> bool:
    """Decide whether an error means that PostgreSQL cannot be used right now.

    Args:
        error: Error raised by a database operation.

    Returns:
        True for connection problems and timeouts. False for everything else,
        such as SQL that names a column which does not exist.
    """
    if isinstance(error, (ProgrammingError, IntegrityError, DataError)):
        return False
    # asyncpg and the operating system report failed connections directly.
    # SQLAlchemy wraps the errors of queries, and has its own pool timeout.
    return isinstance(error, (OSError, asyncpg.PostgresError, SQLAlchemyError))


# Recognises transactions that lost against another one.
def is_transaction_conflict(error: Exception) -> bool:
    """Decide whether repeating a whole transaction can help.

    Args:
        error: Error raised by a database operation.

    Returns:
        True if PostgreSQL undid the transaction only because of others that
        were running at the same time, for example to resolve a deadlock.
    """
    if not isinstance(error, DBAPIError):
        return False
    return getattr(error.orig, "sqlstate", None) in _CONFLICT_CODES
