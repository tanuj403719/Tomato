"""Asynchronous Redis connectivity."""

from redis.asyncio import BlockingConnectionPool, Redis

from app.core.config import Settings


# Creates the shared Redis client together with its connection pool.
def create_redis_client(settings: Settings) -> Redis:
    """Create the application's Redis client.

    No connection is opened here. The pool connects on first use, so this
    succeeds even while Redis is unavailable.

    Args:
        settings: Application settings with the URL and pool configuration.

    Returns:
        An asynchronous client. The caller must close it on shutdown, which
        also closes its connection pool.
    """
    pool = BlockingConnectionPool.from_url(
        settings.redis_url.get_secret_value(),
        max_connections=settings.redis_max_connections,
        # How long to wait for a free connection when all are in use.
        timeout=settings.redis_timeout_seconds,
        # How long to wait for a new connection, and for each reply.
        socket_connect_timeout=settings.redis_timeout_seconds,
        socket_timeout=settings.redis_timeout_seconds,
        # Return text (str) instead of raw bytes.
        decode_responses=True,
    )
    return Redis.from_pool(pool)


# Verifies that Redis accepts connections and answers commands.
async def check_redis(client: Redis) -> None:
    """Send ``PING`` to Redis.

    Args:
        client: The Redis client to check.

    Returns:
        None. Returning normally means Redis is reachable.

    Raises:
        Exception: Any connection, authentication or command error.
    """
    await client.ping()
