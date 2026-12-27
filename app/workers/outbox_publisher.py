"""Background worker that publishes outbox events to Redis.

It runs in a process of its own, independent of the API:

    uv run python -m app.workers.outbox_publisher

Several can run at the same time. Stop one with Ctrl+C.
"""

import asyncio
import logging
import os
import uuid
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
from app.repositories.redis_streams import DispatchStreamRepository
from app.repositories.worker_heartbeats import WorkerHeartbeatRepository, WorkerType
from app.services.outbox_publisher import OutboxPublisherService
from app.services.worker_heartbeat import WorkerHeartbeat
from app.workers.common import pause, stop_on_signals

logger = logging.getLogger(__name__)

# Name of the only loop of this worker in its heartbeats.
_LOOP = "publisher"


# Repeats passes over the outbox until told to stop.
async def run_loop(
    service: OutboxPublisherService,
    settings: Settings,
    stop: asyncio.Event,
    heartbeat: WorkerHeartbeat | None = None,
) -> None:
    """Publish events for as long as the worker runs.

    After a failure, the pauses grow like the retry delays of the events. So a
    long outage causes only an occasional attempt instead of two per second.

    Args:
        service: Handles one batch of events.
        settings: Settings with the ``outbox_...`` values.
        stop: Set when the worker should end.
        heartbeat: Learns how each pass went. It only passes that on.
    """
    failures = 0
    problem = None
    while not stop.is_set():
        try:
            result = await service.publish_batch(stop)
            if result.is_redis_available:
                if heartbeat is not None:
                    heartbeat.succeeded(_LOOP)
                # An empty pass uses only PostgreSQL. It does not show that an
                # outage of Redis is over.
                if result.claimed or problem != "Redis unavailable":
                    failures = 0
                # A full batch suggests that more events are waiting.
                if result.claimed == settings.outbox_batch_size:
                    continue
                await pause(stop, settings.outbox_poll_interval_seconds)
                continue
            failures += 1
            problem = "Redis unavailable"
            error_type = None
        # Nothing may end the worker except a request to stop. Whatever went
        # wrong, no event is lost: claims expire and retry times are stored.
        except Exception as error:
            failures += 1
            error_type = type(error).__name__
            problem = "PostgreSQL unavailable"
            if not is_postgres_outage(error):
                problem = "Unexpected error"
                logger.exception(problem)

        if heartbeat is not None:
            heartbeat.failed(_LOOP, problem)
        delay = calculate_retry_delay(
            failures,
            settings.outbox_retry_base_seconds,
            settings.outbox_retry_max_seconds,
        )
        details = {"failures": failures, "pause_seconds": round(delay, 2)}
        if error_type:
            details["error_type"] = error_type
        logger.warning(f"{problem}, pausing", extra=details)
        await pause(stop, delay)


# Runs a publisher with connections of its own.
async def run_publisher(settings: Settings, stop: asyncio.Event) -> None:
    """Open the connections, publish until told to stop, and close them.

    One engine and one Redis client serve the whole life of the worker. Both
    connect on first use, so the worker also starts while a server is down.

    Args:
        settings: Application settings.
        stop: Set when the worker should end.
    """
    publisher_id = uuid.uuid4().hex[:8]
    # Cleanups run in reverse order, also if something here raises an error.
    async with AsyncExitStack() as cleanup:
        engine = create_postgres_engine(settings)
        cleanup.push_async_callback(engine.dispose)
        redis = create_redis_client(settings)
        cleanup.push_async_callback(redis.aclose)
        service = OutboxPublisherService(
            create_session_factory(engine),
            DispatchStreamRepository(
                redis, settings.redis_key_prefix, settings.dispatch_stream_name
            ),
            settings,
            publisher_id,
        )
        heartbeat = WorkerHeartbeat(
            WorkerHeartbeatRepository(redis, settings.redis_key_prefix),
            WorkerType.OUTBOX_PUBLISHER,
            publisher_id,
            {_LOOP: settings.outbox_poll_interval_seconds},
            settings,
        )
        # Registered last, so it says goodbye before the connections are closed.
        await cleanup.enter_async_context(heartbeat.reporting())
        logger.info(
            "Publisher started", extra={"publisher": publisher_id, "pid": os.getpid()}
        )
        await run_loop(service, settings, stop, heartbeat)
    logger.info("Publisher stopped", extra={"publisher": publisher_id})


# Starts the worker and connects it to the signals of the operating system.
async def main() -> None:
    """Run a publisher until Ctrl+C (SIGINT) or SIGTERM arrives."""
    settings = get_settings()
    configure_logging(settings.log_level)
    await run_publisher(settings, stop_on_signals())


if __name__ == "__main__":
    asyncio.run(main())
