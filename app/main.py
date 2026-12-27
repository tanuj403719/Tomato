"""Application entry point: creates and configures the FastAPI app."""

import gc
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

from fastapi import FastAPI
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.shutdown import notice_stop_signals
from app.db.postgres import (
    check_postgres,
    create_postgres_engine,
    create_session_factory,
)
from app.db.redis import check_redis, create_redis_client
from app.dependencies.operations import create_system_monitor
from app.dependencies.tracking import create_tracking_gateway, create_tracking_notifier
from app.exceptions.handlers import register_exception_handlers
from app.routes import (
    demo,
    docs,
    operations,
    orders,
    payments,
    riders,
    system,
    tracking,
)
from app.routes import eval as eval_routes
from app.services.demo_limits import DemoLimits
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
    if settings.app_env == "production" and not settings.trusted_proxies:
        # Not wrong if visitors really connect directly. Behind a proxy, all of them
        # would share one address, and ten wrong codes of one would lock out everybody.
        logger.warning("TRUSTED_PROXIES is empty: visitors behind a proxy look alike")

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

        app.state.system_monitor = create_system_monitor(
            settings, app.state.session_factory, redis_client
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

    is_production = settings.app_env == "production"
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        debug=settings.app_debug,
        lifespan=lifespan,
        # Without a limit, a single request of some gigabytes would fill the memory,
        # also at endpoints that need no login. The answer to a larger one is 413.
        max_body_size=settings.max_request_body_bytes,
        # We have a page of our own for /docs. The other one, /redoc, loads code from
        # other servers without checking it, which is fine only on the own computer.
        docs_url=None,
        redoc_url=None if is_production else "/redoc",
    )
    app.state.settings = settings
    app.state.demo_limits = DemoLimits(settings)
    if settings.trusted_proxies:
        # Behind a proxy, every connection comes from the proxy. This replaces its
        # address with the one it reports, but only if we know the proxy.
        app.add_middleware(
            ProxyHeadersMiddleware,
            trusted_hosts=[str(network) for network in settings.trusted_proxies],
        )
    register_exception_handlers(app)
    app.include_router(docs.router)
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
    # Likewise. Everybody may start a demonstration. Limits protect the server, and each
    # visitor sees only their own data.
    if settings.demo_mode_enabled:
        logger.info("Demo mode enabled")
        app.include_router(demo.router)
        app.include_router(operations.demo_router)
    # Likewise. It has a code of its own, because it shows the traffic of everybody.
    if settings.operations_mode_enabled:
        logger.info("Operator access enabled")
        app.include_router(operations.operator_router)
    return app


# The object Uvicorn loads through "app.main:app".
app = create_app()

# From time to time, Python stops the program and looks through all objects for garbage.
# The routes, models and libraries are never garbage, but they made these pauses long.
# After freeze(), they are left out. collect() first removes what is garbage already.
gc.collect()
gc.freeze()
