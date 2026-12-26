"""Helpers for tests of the background workers."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.engine import make_url

from app.core.config import Settings
from app.db.redis import create_redis_client
from tests.integration.network import TcpProxy, open_proxy

PROJECT_ROOT = Path(__file__).parents[2]


# Waits for something that another task or process does.
async def wait_until(condition: Callable[[], Awaitable[bool]]) -> None:
    """Check repeatedly until a condition holds.

    Args:
        condition: Asynchronous check.

    Raises:
        TimeoutError: If it does not hold within ten seconds.
    """
    async with asyncio.timeout(10):
        while not await condition():
            await asyncio.sleep(0.02)


# Leads one connection URL of the settings through a proxy.
def through_proxy(url: SecretStr, port: int) -> SecretStr:
    """Replace host and port of a URL.

    Args:
        url: URL of the real server.
        port: Port of the proxy.
    """
    changed = make_url(url.get_secret_value()).set(host="127.0.0.1", port=port)
    return SecretStr(changed.render_as_string(hide_password=False))


# Provides settings whose Redis connection can be broken.
@asynccontextmanager
async def breakable_redis(settings: Settings) -> AsyncIterator[tuple[TcpProxy, Redis]]:
    """Yield a proxy and a client that uses it.

    Args:
        settings: Settings with the address of the real Redis.
    """
    url = make_url(settings.redis_url.get_secret_value())
    async with open_proxy(url.host or "127.0.0.1", url.port or 6379) as proxy:
        client = create_redis_client(
            settings.model_copy(
                update={"redis_url": through_proxy(settings.redis_url, proxy.port)}
            )
        )
        try:
            yield proxy, client
        finally:
            await client.aclose()


# Starts a worker exactly as a person would.
async def start_worker_process(
    module: str, settings: Settings, **environment: str
) -> asyncio.subprocess.Process:
    """Run a worker module in a separate process.

    Args:
        module: Name of the module, such as ``app.workers.outbox_publisher``.
        settings: Settings of the test, passed on as environment variables.
        **environment: Further variables.

    Returns:
        The process. Its log output can be read from ``stderr``.
    """
    database_url = settings.database_url.get_secret_value()
    # The worker would otherwise use the development database from .env.
    assert "/tomato_live_test_" in database_url
    assert settings.redis_key_prefix.startswith("tomato-test-")
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        module,
        cwd=PROJECT_ROOT,
        env=os.environ
        | {
            "DATABASE_URL": database_url,
            "REDIS_URL": settings.redis_url.get_secret_value(),
            "REDIS_KEY_PREFIX": settings.redis_key_prefix,
        }
        | environment,
        stderr=asyncio.subprocess.PIPE,
    )
