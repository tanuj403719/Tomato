"""A complete isolated copy of the system with its website, for tests in a real browser.

    uv run python -m load_testing stack --env isolated --access-code CODE

The website is then at http://127.0.0.1:4200. ``--website-port`` chooses another port.

It is set up like production: website and API have one address, the demo mode is on and
the evaluator API is off. Database, Redis and secrets belong to the load tests alone, so
nothing that happens in the browser can reach the development data.

Beside it runs a small control server for the tests. It reads records directly from
PostgreSQL, because a test that only believes what the page shows would prove little. It
can also stop a program, to see how the page reacts. It is part of the test tools and
not of the application: it listens on this computer only and is never deployed.
"""

import signal
import sys
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.core.config import Settings
from load_testing.checks import find_violations
from load_testing.environment import (
    ROOT,
    LoadTestError,
    Services,
    connect,
    control_container,
    create_settings,
    migrate,
    start_containers,
)

DATABASE = "tomato_stack"
# Browsers refuse some ports for safety, because other programs traditionally use them.
# 4190 is one of those in Firefox. 4200 works in every browser.
WEBSITE_PORT = 4200
CONTROL_PORT = 4191

_WEBSITE = ROOT / "frontend" / "dist" / "index.html"

# Everything that PostgreSQL knows about an order, in one answer.
_ORDER = """
    SELECT o.current_status AS status, o.payment_status, o.dispatch_status,
      o.rider_id::text, o.demo_session_id::text AS session_id,
      (SELECT array_agg(new_status ORDER BY changed_at, id)
         FROM order_status_history WHERE order_id = o.id) AS history,
      (SELECT count(*) FROM payment_events WHERE order_id = o.id) AS payments,
      (SELECT count(*) FROM outbox_events WHERE order_id = o.id) AS events,
      (SELECT count(*) FROM outbox_events WHERE order_id = o.id
         AND published_at IS NOT NULL) AS published_events,
      (SELECT count(*) FROM dispatch_jobs WHERE order_id = o.id) AS jobs,
      (SELECT count(*) FROM dispatch_jobs WHERE order_id = o.id
         AND finished_at IS NOT NULL) AS finished_jobs,
      o.cancellation_reason, o.rejection_reason,
      extract(epoch FROM o.paid_at)::float AS paid_at,
      extract(epoch FROM o.acceptance_deadline)::float AS acceptance_deadline,
      extract(epoch FROM o.cancelled_at)::float AS cancelled_at,
      extract(epoch FROM o.refunded_at)::float AS refunded_at,
      o.total_amount::float AS total,
      (SELECT array_agg(amount::float) FROM refunds WHERE order_id = o.id) AS refunds,
      (SELECT array_agg(e.event_type ORDER BY e.occurred_at) FROM refund_events e
         JOIN refunds r ON r.id = e.refund_id WHERE r.order_id = o.id) AS refund_events
    FROM orders o WHERE o.id = $1
"""
_OFFERS = """
    SELECT r.rider_id::text, r.status,
      extract(epoch FROM r.offered_at)::float AS offered_at,
      extract(epoch FROM r.expires_at)::float AS expires_at,
      extract(epoch FROM r.responded_at)::float AS responded_at
    FROM rider_offers r WHERE r.order_id = $1 ORDER BY r.offered_at, r.id
"""


# Describes the configuration of the copy.
def create_stack_settings(access_code: str, **changes: Any) -> Settings:
    """Return settings like those of the public demo, with limits that fit to tests.

    Args:
        access_code: Code that starts a demo. The caller chooses it, so that no code is
            printed anywhere.
        **changes: Settings that differ from that.
    """
    return create_settings(
        f"stack-{uuid.uuid4().hex[:8]}",
        database=DATABASE,
        **{
            "eval_api_enabled": False,
            "demo_mode_enabled": True,
            "demo_access_code": access_code,
            # The browser reaches the website over HTTP here.
            "demo_cookie_secure": False,
            "dispatch_offer_batch_size": 3,
            # Every test starts a demo of its own, much faster than people do.
            "demo_max_active_sessions": 100,
            "demo_max_new_sessions_per_hour": 1000,
            "demo_max_attempts": 1000,
        }
        | changes,
    )


# Gives the copy an empty database.
async def _create_database() -> None:
    """Replace the database of an earlier start with a new one."""
    connection = await connect("postgres")
    try:
        await connection.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        await connection.execute(f"CREATE DATABASE {DATABASE}")
    finally:
        await connection.close()
    migrate(DATABASE)


# Opens a connection for one question.
async def _ask[T](question: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
    """Return the answer of PostgreSQL.

    Args:
        question: Gets a connection to the database of the copy.
    """
    connection = await connect(DATABASE)
    try:
        return await question(connection)
    finally:
        await connection.close()


# Builds the server that the tests ask.
def create_control_server(services: Services) -> Starlette:
    """Return an application that reads records, and stops and starts programs.

    Args:
        services: Running programs of the copy.
    """

    # Reads one order.
    async def read_order(request: Request) -> Response:
        """Return what PostgreSQL knows about an order, or 404.

        Args:
            request: Contains the ID of the order.
        """
        order_id = request.path_params["order_id"]

        # Asks for the order and its offers.
        async def ask(connection: asyncpg.Connection) -> dict[str, Any] | None:
            """Return the record, or None.

            Args:
                connection: Connection to the database of the copy.
            """
            order = await connection.fetchrow(_ORDER, order_id)
            offers = await connection.fetch(_OFFERS, order_id)
            return order and dict(order) | {"offers": [dict(offer) for offer in offers]}

        order = await _ask(ask)
        return JSONResponse(order, status_code=200 if order else 404)

    # Checks all guarantees.
    async def read_violations(_: Request) -> Response:
        """Return the business rules that are broken in the database. Empty is good."""
        return JSONResponse(await _ask(find_violations))

    # Stops or starts something.
    async def control(request: Request) -> Response:
        """Stop or start a program or a server of the copy.

        Args:
            request: Contains the name and the action.
        """
        name, action = request.path_params["name"], request.path_params["action"]
        if name in ("postgres", "redis") and action in ("start", "stop"):
            control_container(action, name)
        elif name in services.names and action == "stop":
            services.stop(name)
        elif name in services.names and action == "start":
            services.start(name)
        else:
            return JSONResponse({"detail": "Unknown"}, status_code=404)
        return Response(status_code=204)

    return Starlette(
        routes=[
            Route("/orders/{order_id:uuid}", read_order),
            Route("/violations", read_violations),
            Route("/control/{name}/{action}", control, methods=["POST"]),
        ]
    )


# Prepares everything that must exist before the first program starts.
async def prepare_stack() -> None:
    """Start the containers and create the database.

    Raises:
        LoadTestError: If the website was not built yet.
    """
    if not _WEBSITE.exists():
        raise LoadTestError("Build the website first: cd frontend && npm run build")
    start_containers()
    await _create_database()


# Runs the copy until it is told to stop.
def run_stack(settings: Settings, website_port: int = WEBSITE_PORT) -> None:
    """Start all programs, and stop them on Ctrl+C or SIGTERM.

    Args:
        settings: Result of ``create_stack_settings``.
        website_port: Port of the website on this computer.
    """
    # Without this, SIGTERM would end this program at once and leave the others running.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    services = Services(settings, "stack", website_port=website_port)
    with services.running():
        print(f"Website: http://127.0.0.1:{website_port}", flush=True)
        print("Stop it with Ctrl+C.", flush=True)
        try:
            uvicorn.run(
                create_control_server(services),
                host="127.0.0.1",
                port=CONTROL_PORT,
                log_level="warning",
            )
        except KeyboardInterrupt:
            print("Stopping")
