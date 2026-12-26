"""FastAPI dependency that provides database sessions."""

from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession


# Provides one database session per request and always cleans it up.
async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a database session for the current request.

    The caller decides when to ``commit()``. If an exception escapes, or
    nothing was committed, closing the session rolls the transaction back and
    returns the connection to the pool.

    Args:
        request: The current request, used to reach the session factory that
            was created at application startup.

    Yields:
        A session that is open for the duration of the request.
    """
    async with request.app.state.session_factory() as session:
        yield session
