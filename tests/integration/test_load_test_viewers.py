"""Tests of the simulated viewers that the load tests use."""

import asyncio

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.models import DemoSessionRecord, Order
from app.models.enums import OrderStatus
from load_testing.api import Api
from load_testing.environment import LoadTestError
from load_testing.metrics import Recorder
from load_testing.seeding import SEED_PREFIX
from load_testing.viewers import OPERATOR_VIEW, OVERVIEW_PAGE, Viewers
from tests.integration.operations import run_workers
from tests.integration.tracking import serve


# Creates viewers for a server of a test.
def make_viewers(
    base_url: str, settings: Settings, number: int
) -> tuple[Viewers, Recorder]:
    """Return viewers who ask 25 times as often as real ones, and their results.

    Args:
        base_url: Address of the server.
        settings: Its settings.
        number: Number of viewers.
    """
    recorder = Recorder()
    recorder.stage = "test"
    api = Api(base_url, settings.payment_webhook_secret, recorder, 50)
    return Viewers(api, base_url, settings, number, speed=25), recorder


# Checks the complete visit.
@pytest.mark.usefixtures("no_old_jobs", "no_old_events")
async def test_viewers_look_at_real_deliveries(
    engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Each viewer gets a demo with deliveries, asks all questions, and ends the demo.

    Args:
        engine: Engine connected to the test database.
        redis: Client for the Redis server.
        settings: Settings of the test.
    """

    # Does the work of both background programs.
    async def dispatch() -> None:
        """Publish events and make offers until the test cancels it."""
        while True:
            await run_workers(engine, redis, settings)
            await asyncio.sleep(0.02)

    async with serve(settings) as server:
        viewers, recorder = make_viewers(str(server.client.base_url), settings, 2)
        workers = asyncio.create_task(dispatch())
        try:
            await viewers.prepare()
        finally:
            workers.cancel()
            await asyncio.gather(workers, return_exceptions=True)
        await viewers.start()
        await asyncio.sleep(1.2)
        await viewers.stop()

    answers = recorder.summary("test", 1)["requests"]
    questions = [
        path
        for page in (OVERVIEW_PAGE, OPERATOR_VIEW)
        for _, paths in page
        for path, _ in paths
    ]
    assert answers.keys() == {f"GET {path}" for path in questions}
    for name, values in answers.items():
        assert values["succeeded"] == values["attempted"] >= 2, name

    async with AsyncSession(engine) as session:
        orders = (
            await session.execute(
                select(Order.demo_session_id, Order.current_status).where(
                    Order.idempotency_key.startswith(SEED_PREFIX)
                )
            )
        ).all()
        demos = {demo_id for demo_id, _ in orders}
        endings = (
            await session.scalars(
                select(DemoSessionRecord.ended_at).where(
                    DemoSessionRecord.id.in_(demos)
                )
            )
        ).all()
    assert [status for _, status in orders] == [OrderStatus.DELIVERED] * 6
    assert len(endings) == 2
    assert None not in endings


# Checks the message for a version that has no demonstrations.
async def test_a_refusal_ends_the_load_test(settings: Settings) -> None:
    """Without the demo mode, the load test stops and says why.

    Args:
        settings: Settings of the test.
    """
    without_demos = settings.model_copy(update={"demo_mode_enabled": False})
    async with serve(without_demos) as server:
        viewers, _ = make_viewers(str(server.client.base_url), settings, 1)
        with pytest.raises(LoadTestError, match="viewers cannot start.*404"):
            await viewers.prepare()
        await viewers.stop()
