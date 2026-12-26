"""Application entry point: creates and configures the FastAPI app."""

import gc
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

from fastapi import FastAPI

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.shutdown import notice_stop_signals
from app.db.postgres import (
    check_postgres,
    create_postgres_engine,
    create_session_factory,
)
from app.db.redis import check_redis, create_redis_client
from app.dependencies.tracking import create_tracking_gateway, create_tracking_notifier
from app.exceptions.handlers import register_exception_handlers
from app.routes import eval as eval_routes
from app.routes import orders, payments, riders, system, tracking
from app.services.health import HealthService

logger = logging.getLogger(__name__)


# Creates infrastructure resources at startup and releases them at shutdown.
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage resources that live as long as the application.

    Args:
        app: The application whose ``state`` will hold the resources.

    Yields:
        None. The application serves requests while this is suspended.

    Raises:
        Exception: Any error while creating a resource. Resources that were
            already created are released before the error continues.
    """
    settings: Settings = app.state.settings
    logger.info("Application starting", extra={"environment": settings.app_env})

    # The stack runs every registered cleanup in reverse order when the block
    # ends, whether by normal shutdown or by an error halfway through startup.
    async with AsyncExitStack() as cleanup:
        engine = create_postgres_engine(settings)
        cleanup.push_async_callback(engine.dispose)

        redis_client = create_redis_client(settings)
        cleanup.push_async_callback(redis_client.aclose)

        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis_client
        app.state.health_service = HealthService(
            postgres_check=partial(check_postgres, engine),
            redis_check=partial(check_redis, redis_client),
            timeout_seconds=settings.health_check_timeout_seconds,
        )

        app.state.tracking_notifier = create_tracking_notifier(settings, redis_client)
        gateway = create_tracking_gateway(
            settings, app.state.session_factory, redis_client
        )
        app.state.tracking_gateway = gateway
        # Registered last, so its tasks end before the connections are closed.
        await cleanup.enter_async_context(gateway.run())
        # Open streams must end first. Otherwise the server would wait for them
        # and never get to the cleanup.
        cleanup.enter_context(notice_stop_signals(gateway.end_streams))

        # A failed check does not stop startup: the app stays alive, reports
        # 503 on /health, and recovers by itself once the dependency returns.
        readiness = await app.state.health_service.check_readiness()
        logger.info("Application started", extra={"readiness": readiness.status})

        yield

        logger.info("Application shutting down")
    logger.info("Application stopped")


# Builds a configured application instance.
def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the FastAPI application.

    Args:
        settings: Settings to use. Tests pass their own; when omitted, they
            are loaded from the environment.

    Returns:
        The configured application.

    Raises:
        pydantic.ValidationError: If the environment configuration is invalid.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        debug=settings.app_debug,
        lifespan=lifespan,
    )
    app.state.settings = settings
    register_exception_handlers(app)
    app.include_router(system.router)
    app.include_router(orders.router)
    app.include_router(tracking.router)
    app.include_router(riders.router)
    app.include_router(payments.router)
    # When disabled, the endpoint does not exist at all: it answers 404 and is
    # missing from Swagger UI.
    if settings.eval_api_enabled:
        logger.warning("Evaluator API enabled: anyone can create actors and tokens")
        app.include_router(eval_routes.router)
    return app


# The object Uvicorn loads through "app.main:app".
app = create_app()

# From time to time, Python stops the program and looks through all objects for garbage.
# The routes, models and libraries are never garbage, but they made these pauses long.
# After freeze(), they are left out. collect() first removes what is garbage already.
gc.collect()
gc.freeze()
