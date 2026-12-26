"""Background worker that finds riders for orders.

It runs in a process of its own, independent of the API and the publisher:

    uv run python -m app.workers.dispatch_worker

Several can run at the same time. Stop one with Ctrl+C.
"""

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.retry import calculate_retry_delay
from app.db.postgres import (
    create_postgres_engine,
    create_session_factory,
    is_postgres_outage,
)
from app.db.redis import create_redis_client
from app.dependencies.riders import create_rider_location_service
from app.dependencies.tracking import create_tracking_notifier
from app.exceptions.dispatch import RedisUnavailableError
from app.repositories.redis_streams import DispatchConsumerRepository
from app.services.dispatch import DispatchService
from app.services.dispatch_consumer import DispatchConsumerService
from app.services.maintenance import DispatchReconciler, RiderCleanup
from app.workers.common import pause, stop_on_signals

logger = logging.getLogger(__name__)


# Repeats one kind of work until told to stop.
async def run_loop(
    name: str,
    work: Callable[[asyncio.Event], Awaitable[bool]],
    settings: Settings,
    stop: asyncio.Event,
    pause_seconds: float | None = None,
    wake: asyncio.Event | None = None,
) -> None:
    """Call ``work`` again and again, and survive every failure.

    Args:
        name: Name of the loop in the logs.
        work: Does one round. It returns False if there was nothing to do.
        settings: Settings with the ``dispatch_...`` values.
        stop: Set when the worker should end.
        pause_seconds: Time until the next round after one without work. By default,
            the poll interval of the scheduler.
        wake: Ends such a pause early. Pauses after a failure are never shortened.
    """
    if pause_seconds is None:
        pause_seconds = settings.dispatch_scheduler_poll_interval_seconds
    failures = 0
    problem = None
    while not stop.is_set():
        try:
            if await work(stop):
                failures = 0
                problem = None
                continue
            # A round without work used only PostgreSQL. It does not show that an
            # outage of Redis is over.
            if problem != "Redis unavailable":
                failures = 0
            await pause(stop, pause_seconds, wake)
            continue
        # Nothing may end the loop except a request to stop. Whatever went wrong,
        # unfinished work is still recorded in PostgreSQL or pending in Redis.
        except Exception as error:
            failures += 1
            error_type = type(error).__name__
            if isinstance(error, RedisUnavailableError):
                problem, error_type = "Redis unavailable", str(error)
            elif is_postgres_outage(error):
                problem = "PostgreSQL unavailable"
            else:
                problem = "Unexpected error"
                logger.exception(problem, extra={"loop": name})

        delay = calculate_retry_delay(
            failures,
            settings.dispatch_retry_base_seconds,
            settings.dispatch_retry_max_seconds,
        )
        logger.warning(
            f"{problem}, pausing",
            extra={
                "loop": name,
                "error_type": error_type,
                "failures": failures,
                "pause_seconds": round(delay, 2),
            },
        )
        await pause(stop, delay)


# Runs a dispatch worker with connections of its own.
async def run_worker(settings: Settings, stop: asyncio.Event) -> None:
    """Open the connections, run all loops until told to stop, and clean up.

    The loops share one engine and one Redis client, but each command borrows a
    connection of its own. A loop that waits never holds up the others.

    Args:
        settings: Application settings.
        stop: Set when the worker should end.
    """
    # Random, so two workers can never be the same consumer of the group.
    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    # Cleanups run in reverse order, also if something here raises an error.
    async with AsyncExitStack() as cleanup:
        engine = create_postgres_engine(settings)
        cleanup.push_async_callback(engine.dispose)
        redis = create_redis_client(settings)
        cleanup.push_async_callback(redis.aclose)
        session_factory = create_session_factory(engine)
        notifier = create_tracking_notifier(settings, redis)
        # Set for each new job, so the scheduler need not wait for its next look.
        # Jobs of other workers and expired offers are still found by looking.
        has_new_job = asyncio.Event()

        consumer = DispatchConsumerService(
            session_factory,
            DispatchConsumerRepository(
                redis,
                settings.redis_key_prefix,
                settings.dispatch_stream_name,
                settings.dispatch_consumer_group,
                worker_id,
            ),
            notifier,
            has_new_job.set,
            settings,
            worker_id,
        )
        dispatch = DispatchService(
            session_factory,
            lambda session: create_rider_location_service(settings, session, redis),
            notifier,
            settings,
            worker_id,
        )
        reconciler = DispatchReconciler(
            session_factory, notifier, has_new_job.set, settings, worker_id
        )
        rider_cleanup = RiderCleanup(
            session_factory,
            lambda session: create_rider_location_service(settings, session, redis),
            settings,
        )
        logger.info(
            "Dispatch worker started",
            extra={
                "worker": worker_id,
                "pid": os.getpid(),
                "offer_batch_size": settings.dispatch_offer_batch_size,
            },
        )
        reconcile_seconds = settings.dispatch_reconcile_interval_seconds
        cleanup_seconds = settings.rider_cleanup_interval_seconds
        # The block ends when all loops have ended.
        async with asyncio.TaskGroup() as loops:
            for loop in (
                run_loop("consumer", consumer.consume, settings, stop),
                run_loop(
                    "scheduler",
                    dispatch.process_due_jobs,
                    settings,
                    stop,
                    wake=has_new_job,
                ),
                run_loop(
                    "reconciler",
                    reconciler.reconcile,
                    settings,
                    stop,
                    reconcile_seconds,
                ),
                run_loop(
                    "cleanup", rider_cleanup.clean_up, settings, stop, cleanup_seconds
                ),
            ):
                loops.create_task(loop)
    logger.info("Dispatch worker stopped", extra={"worker": worker_id})


# Starts the worker.
async def main() -> None:
    """Run a dispatch worker until Ctrl+C (SIGINT) or SIGTERM arrives."""
    settings = get_settings()
    configure_logging(settings.log_level)
    await run_worker(settings, stop_on_signals())


if __name__ == "__main__":
    asyncio.run(main())
