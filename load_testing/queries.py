"""Shows how PostgreSQL executes the most important queries.

The queries are not copied here. The real repositories run, and every statement they
send is also sent with ``EXPLAIN (ANALYZE, BUFFERS)`` in front. So the plans always
belong to the current code.
"""

import json
import statistics
import uuid
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from typing import Any

import asyncpg
from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.postgres import create_postgres_engine
from app.repositories.dispatch_jobs import DispatchJobRepository
from app.repositories.orders import OrderRepository
from app.repositories.outbox import OutboxRepository
from app.repositories.refunds import RefundRepository
from app.repositories.rider_offers import RiderOfferRepository
from app.repositories.riders import RiderRepository
from load_testing.environment import connect, create_settings, reset_database
from load_testing.runner import Options
from load_testing.seeding import Progress, plan_orders, seed_orders

REPETITIONS = 20
# Orders in each state, about as many as at ten times the average load.
_PICKED_UP = 1500
_ASSIGNED = 500
_OFFERED = 200
_DUE = 20
_WAITING = 20
_LOST = 20
# Paid orders whose restaurant has not answered, a few of them for too long.
_UNANSWERED = 100
_OVERDUE = 20
# Rejected long ago, and rejected right now.
_REFUNDED = 2000
_TO_REFUND = 20
# Added for the reconciliation. The measurement is repeated without it.
_EVENT_INDEX = "ix_outbox_events_order_id"
_EXPLAINABLE = ("SELECT", "INSERT", "UPDATE", "DELETE", "WITH")

type _Query = Callable[[AsyncSession], Awaitable[Any]]


# Creates a busy moment on top of the past days.
async def _prepare_scene(database: asyncpg.Connection) -> dict[str, list[uuid.UUID]]:
    """Save active orders in every state.

    Args:
        database: Connection to a fresh load test database.

    Returns:
        IDs for the queries, by kind.
    """
    people: dict[str, list[uuid.UUID]] = {}
    for table, number in (("customers", 2000), ("restaurants", 100), ("riders", 2000)):
        people[table] = [uuid.uuid4() for _ in range(number)]
        extra = {"restaurants": ("address", "latitude", "longitude")}.get(table, ())
        values = ("Query Street", 28.6, 77.2)[: len(extra)]
        await database.copy_records_to_table(
            table,
            records=[(key, "Query", *values) for key in people[table]],
            columns=["id", "name", *extra],
        )
    ids: dict[str, list[uuid.UUID]] = {"riders": people["riders"]}
    for name, count, progress in (
        ("picked_up", _PICKED_UP, Progress.PICKED_UP),
        ("assigned", _ASSIGNED, Progress.ASSIGNED),
        ("offered", _OFFERED, Progress.OFFERED),
        ("due", _DUE, Progress.OFFERED),
        ("waiting", _WAITING, Progress.OFFERED),
        ("lost", _LOST, Progress.OFFERED),
        ("unanswered", _UNANSWERED, Progress.PAID),
        ("overdue", _OVERDUE, Progress.PAID),
        ("refunded", _REFUNDED, Progress.PAID),
        ("to refund", _TO_REFUND, Progress.PAID),
    ):
        orders = plan_orders(
            count, people["customers"], people["restaurants"], people["riders"]
        )
        await seed_orders(database, orders, progress)
        ids[name] = [order.id for order in orders]
    await database.execute(
        "UPDATE dispatch_jobs SET available_at = now() - interval '1 second' "
        "WHERE order_id = ANY($1)",
        ids["due"],
    )
    not_started = ids["waiting"] + ids["lost"]
    for statement in (
        "DELETE FROM dispatch_jobs WHERE order_id = ANY($1)",
        "DELETE FROM rider_offers WHERE order_id = ANY($1)",
        "UPDATE orders SET dispatch_status = 'NOT_STARTED' WHERE id = ANY($1)",
    ):
        await database.execute(statement, not_started)
    await database.execute(
        "UPDATE outbox_events SET published_at = NULL WHERE order_id = ANY($1)",
        ids["waiting"],
    )
    await _add_refunds(database, ids)
    await database.execute("VACUUM ANALYZE")
    return ids


# Lets time pass for the orders that wait for a restaurant.
async def _add_refunds(
    database: asyncpg.Connection, ids: dict[str, list[uuid.UUID]]
) -> None:
    """Set deadlines, and cancel some orders like the application does.

    Args:
        database: Connection to the load test database.
        ids: Orders by kind.
    """
    for name, seconds in (("unanswered", 60), ("overdue", -1)):
        await database.execute(
            "UPDATE orders SET acceptance_deadline = "
            "greatest(now() + $2, paid_at + interval '1 second') WHERE id = ANY($1)",
            ids[name],
            timedelta(seconds=seconds),
        )
    for name, state in (("refunded", "REFUNDED"), ("to refund", "REFUND_PENDING")):
        await database.execute(
            """
            UPDATE orders SET current_status = 'CANCELLED', cancelled_at = now(),
              dispatch_status = 'CANCELLED', payment_status = $2::text,
              cancellation_reason = 'RESTAURANT_REJECTED',
              rejection_reason = 'KITCHEN_TOO_BUSY',
              refunded_at = CASE WHEN $2::text = 'REFUNDED' THEN now() END
            WHERE id = ANY($1)
            """,
            ids[name],
            state,
        )
        await database.execute(
            """
            INSERT INTO refunds
              (id, order_id, amount, reason, refunded_at, provider_reference)
            SELECT gen_random_uuid(), id, total_amount, cancellation_reason,
              refunded_at, CASE WHEN refunded_at IS NOT NULL THEN 'receipt' END
            FROM orders WHERE id = ANY($1)
            """,
            ids[name],
        )


# Lists what is measured.
def _list_queries(ids: dict[str, list[uuid.UUID]]) -> dict[str, _Query]:
    """Return the repository calls by name.

    Args:
        ids: Result of ``_prepare_scene``.
    """
    minute = timedelta(minutes=1)
    order_id, rider_id = ids["offered"][0], ids["riders"][0]
    lease = timedelta(seconds=30)
    return {
        "free places of 64 riders": lambda session: RiderRepository(
            session
        ).find_free_capacity(ids["riders"][:64]),
        "lock one order": lambda session: OrderRepository(session).lock_order(order_id),
        "offers of one rider": lambda session: RiderOfferRepository(
            session
        ).list_active(rider_id),
        "riders asked before": lambda session: RiderOfferRepository(
            session
        ).find_asked_riders(order_id),
        "claim due jobs": lambda session: DispatchJobRepository(session).claim(
            uuid.uuid4(), 10, lease
        ),
        "claim waiting events": lambda session: OutboxRepository(session).claim(
            uuid.uuid4(), 20, lease
        ),
        "find overdue orders": lambda session: OrderRepository(
            session
        ).lock_overdue_orders(10),
        "claim due refunds": lambda session: RefundRepository(session).claim(
            uuid.uuid4(), 10, lease
        ),
        "one order (tracking snapshot)": lambda session: OrderRepository(
            session
        ).find_order(ids["picked_up"][0]),
        "500 orders (tracking refresh)": lambda session: OrderRepository(
            session
        ).find_orders(ids["picked_up"][:500]),
        "find lost messages": lambda session: DispatchJobRepository(
            session
        ).find_lost_messages(minute, 50),
        "find orders without event": lambda session: DispatchJobRepository(
            session
        ).find_orders_without_event(minute, 50),
    }


# Collects the steps of a plan.
def _walk(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield a node of a plan and everything below it.

    Args:
        node: Node as described by PostgreSQL.
    """
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


# Shortens a plan to what matters.
def _describe(plan: dict[str, Any]) -> list[str]:
    """Return the ways in which tables are read.

    Args:
        plan: Uppermost node of a plan.
    """
    steps = []
    for node in _walk(plan):
        table = node.get("Relation Name")
        index = node.get("Index Name")
        if table is None and index is None:
            continue
        read = node["Actual Rows"] * node["Actual Loops"]
        skipped = node.get("Rows Removed by Filter", 0) * node["Actual Loops"]
        name = " ".join(filter(None, (node["Node Type"], table, index)))
        steps.append(f"{name}: {read:g} rows, {skipped:g} skipped")
    return steps


# Measures one repository call.
async def _measure(session: AsyncSession, query: _Query) -> list[dict[str, Any]]:
    """Run a call several times and undo each run.

    Args:
        session: Session connected to the load test database.
        query: The call.

    Returns:
        For each statement of the call: milliseconds for execution (median), blocks
        that were read, and the steps.
    """
    plans: list[list[dict[str, Any]]] = []

    # Sends every statement a second time, with EXPLAIN.
    def explain(
        connection: Connection,
        _cursor: Any,
        statement: str,
        parameters: Any,
        _context: Any,
        _many: bool,
    ) -> None:
        """Record the plan of a statement before it runs.

        Args:
            connection: Connection that runs the statement.
            _cursor: Unused.
            statement: SQL text with placeholders.
            parameters: Values of the placeholders.
            _context: Unused.
            _many: Unused.
        """
        # Neither EXPLAIN itself nor commands such as SAVEPOINT can be explained.
        if not statement.startswith(_EXPLAINABLE):
            return
        result = connection.exec_driver_sql(
            f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}", parameters
        ).scalar_one()
        plans[-1].append((json.loads(result) if isinstance(result, str) else result)[0])

    connection = await session.connection()
    event.listen(connection.sync_connection, "before_cursor_execute", explain)
    try:
        for _ in range(REPETITIONS):
            plans.append([])
            async with session.begin_nested() as savepoint:
                await query(session)
                await savepoint.rollback()
            session.expunge_all()
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", explain)

    results = []
    for runs in zip(*(plans), strict=True):
        last = runs[-1]
        if "Plan" not in last or not _describe(last["Plan"]):
            continue
        results.append(
            {
                "execution_ms": round(
                    statistics.median(run["Execution Time"] for run in runs), 3
                ),
                "blocks": last["Plan"].get("Shared Hit Blocks", 0)
                + last["Plan"].get("Shared Read Blocks", 0),
                "steps": _describe(last["Plan"]),
            }
        )
    return results


# Measures all queries.
async def run_queries(options: Options) -> dict[str, Any]:
    """Explain the queries on a database with many old and some active orders.

    Args:
        options: Only ``code`` is used, for the schema.

    Returns:
        The results by name.
    """
    await reset_database(options.code)
    database = await connect()
    engine = create_postgres_engine(create_settings("load-queries"))
    try:
        ids = await _prepare_scene(database)
        queries = _list_queries(ids)
        results: dict[str, Any] = {
            "orders": await database.fetchval("SELECT count(*) FROM orders"),
        }
        async with AsyncSession(engine) as session:
            for name, query in queries.items():
                results[name] = await _measure(session, query)
            # Undone at the end, together with everything else.
            await session.execute(text(f"DROP INDEX IF EXISTS {_EVENT_INDEX}"))
            for name in ("find lost messages", "find orders without event"):
                results[f"{name}, without {_EVENT_INDEX}"] = await _measure(
                    session, queries[name]
                )
            await session.rollback()
        return results
    finally:
        await engine.dispose()
        await database.close()
