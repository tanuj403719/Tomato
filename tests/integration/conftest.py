"""Fixtures that provide an isolated test database and isolated Redis keys."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from alembic import command
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import URL, func, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.db.redis import create_redis_client
from app.main import create_app
from app.models import DispatchJob, Order, OutboxEvent, Refund
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from tests.helpers import open_started_client
from tests.integration.database import alembic_config, temporary_database
from tests.integration.factories import cancelled_and_refunded

WEBHOOK_SECRET = "integration-test-secret"
JWT_SECRET = "integration-test-secret-for-signing-tokens"
OPERATOR_CODE = "integration-test-operator-code"


# Creates one migrated database for the whole test run.
@pytest.fixture(scope="session")
def migrated_database() -> Iterator[URL]:
    """Yield the URL of a temporary database with the latest schema.

    The schema comes from the migrations, not from the models, so the tests
    check what will really exist in production.
    """
    with temporary_database() as url:
        command.upgrade(alembic_config(url), "head")
        yield url


# Provides an engine for tests that need several real transactions.
@pytest.fixture
async def engine(migrated_database: URL) -> AsyncIterator[AsyncEngine]:
    """Yield an engine connected to the test database.

    Args:
        migrated_database: URL of the test database.
    """
    # NullPool opens a separate connection for each transaction.
    test_engine = create_async_engine(migrated_database, poolclass=NullPool)
    yield test_engine
    await test_engine.dispose()


# Provides a session whose changes disappear after the test.
@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Yield a session that is never committed.

    Tests call ``flush()``, which sends changes to PostgreSQL and checks every
    constraint. Closing the session then rolls everything back.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine, expire_on_commit=False) as test_session:
        yield test_session


# Describes an application that cannot touch development data.
@pytest.fixture
async def settings(migrated_database: URL) -> AsyncIterator[Settings]:
    """Yield settings with the test database and Redis keys of their own.

    Afterwards exactly those keys are deleted. Redis is never flushed, because
    it is shared with development.

    Args:
        migrated_database: URL of the test database.
    """
    test_settings = Settings(
        app_env="test",
        database_url=migrated_database.render_as_string(hide_password=False),
        redis_key_prefix=f"tomato-test-{uuid.uuid4().hex}",
        payment_webhook_secret=WEBHOOK_SECRET,
        payment_webhook_tolerance_seconds=300,
        jwt_secret=JWT_SECRET,
        eval_api_enabled=True,
        demo_mode_enabled=True,
        # Tests talk plain HTTP, over which a secure cookie would not be sent back.
        demo_cookie_secure=False,
        # All visitors of a test have the same address, and some tests start many demos.
        demo_max_attempts=1000,
        # Tests ask much faster than people. The limits have tests of their own.
        demo_requests_per_second=10_000,
        demo_operations_per_second=10_000,
        demo_locations_per_second=10_000,
        demo_acceptances_per_second=10_000,
        operations_mode_enabled=True,
        operations_access_code=OPERATOR_CODE,
        operations_cookie_secure=False,
        rider_inactivity_timeout_seconds=60,
        rider_search_radius_km=3,
        rider_search_max_candidates=1000,
        # Tests should not wait for messages that will not come.
        dispatch_stream_block_ms=10,
    )
    yield test_settings
    client = create_redis_client(test_settings)
    prefix = test_settings.redis_key_prefix
    await client.delete(
        f"{prefix}:riders:geo",
        f"{prefix}:riders:last_seen",
        f"{prefix}:{test_settings.dispatch_stream_name}",
    )
    # The names of these keys contain hashes or random IDs. SCAN finds them in small
    # steps, and the pattern matches only this test.
    for pattern in (
        f"{prefix}:demo:*",
        f"{prefix}:demo-riders:*",
        f"{prefix}:operations:*",
        f"{prefix}:workers:*",
    ):
        async for key in client.scan_iter(match=pattern, count=1000):
            await client.delete(key)
    await client.aclose()


# Provides direct access to Redis for preparing and checking tests.
@pytest.fixture
async def redis(settings: Settings) -> AsyncIterator[Redis]:
    """Yield a client for the Redis server used by the application.

    Args:
        settings: Settings of the application under test.
    """
    client = create_redis_client(settings)
    yield client
    await client.aclose()


# Starts the application with the temporary database.
@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[AsyncClient]:
    """Yield a client for an application that uses the test database.

    Args:
        settings: Settings of the application under test.
    """
    async with open_started_client(create_app(settings)) as http_client:
        yield http_client


# Provides a flag that nobody has set.
@pytest.fixture
def stop() -> asyncio.Event:
    """Return the signal that ends a worker."""
    return asyncio.Event()


# Keeps jobs of other tests from being handled in this one.
@pytest.fixture
async def no_old_jobs(engine: AsyncEngine) -> None:
    """Finish all jobs that earlier tests left in the temporary database.

    READY orders without a job are cancelled. Otherwise a worker would take their
    messages for lost and create jobs for them.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DispatchJob)
            .where(DispatchJob.finished_at.is_(None))
            .values(finished_at=func.now(), claim_token=None)
        )
        await session.execute(
            update(Order)
            .where(
                Order.current_status == OrderStatus.READY,
                Order.dispatch_status == DispatchStatus.NOT_STARTED,
            )
            .values(cancelled_and_refunded())
        )


# Keeps cancelled orders of other tests from being handled in this one.
@pytest.fixture
async def no_old_refunds(engine: AsyncEngine) -> None:
    """Finish all refunds of earlier tests, and forget their deadlines.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Refund)
            .where(Refund.refunded_at.is_(None))
            .values(
                refunded_at=func.now(),
                failed_at=None,
                claim_token=None,
                provider_reference="finished by a test",
            )
        )
        await session.execute(
            update(Order)
            .where(
                Order.payment_status.in_(
                    [PaymentStatus.REFUND_PENDING, PaymentStatus.REFUND_FAILED]
                )
            )
            .values(payment_status=PaymentStatus.REFUNDED, refunded_at=func.now())
        )
        await session.execute(
            update(Order)
            .where(Order.current_status == OrderStatus.PLACED)
            .values(acceptance_deadline=None)
        )


# Keeps events of other tests from being published in this one.
@pytest.fixture
async def no_old_events(engine: AsyncEngine) -> None:
    """Mark all waiting events in the temporary database as published.

    Rejected events are not waiting, so they stay as they are.

    Args:
        engine: Engine connected to the test database.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.published_at.is_(None),
                OutboxEvent.rejected_at.is_(None),
            )
            .values(published_at=func.now(), claim_token=None)
        )
