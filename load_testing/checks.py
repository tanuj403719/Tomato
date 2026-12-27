"""Looks into PostgreSQL and Redis: is everything correct, and where is work waiting?"""

from datetime import UTC, datetime
from typing import Any

import asyncpg
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from app.core.config import Settings
from load_testing.seeding import SEED_PREFIX

# Each query counts broken guarantees. The answer must always be 0. A single statement
# sees one consistent state, so these checks are also valid while orders are changing.
# "checked" contains the orders placed since a given time.
INVARIANTS = {
    "an order has two accepted offers": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN rider_offers r
        ON r.order_id = o.id AND r.status = 'ACCEPTED'
        GROUP BY o.id HAVING count(*) > 1) AS x""",
    "the assigned rider is not the one who accepted": """
        SELECT count(*) FROM checked o LEFT JOIN rider_offers r
        ON r.order_id = o.id AND r.status = 'ACCEPTED'
        WHERE o.rider_id IS DISTINCT FROM r.rider_id""",
    # Always looks at all active orders, because a rider can carry older ones.
    "a rider carries more orders than allowed": """
        SELECT count(*) FROM (SELECT FROM orders o JOIN riders r ON r.id = o.rider_id
        WHERE o.rider_id IS NOT NULL AND o.current_status IN ('READY', 'PICKED_UP')
        GROUP BY r.id HAVING count(*) > r.capacity) AS x""",
    "one key created two orders": """
        SELECT count(*) FROM (SELECT FROM checked
        GROUP BY customer_id, idempotency_key HAVING count(*) > 1) AS x""",
    "an order was paid twice": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN payment_events p
        ON p.order_id = o.id GROUP BY o.id HAVING count(*) > 1) AS x""",
    "an order is paid without a payment event": """
        SELECT count(*) FROM checked o WHERE paid_at IS NOT NULL
        AND NOT EXISTS (SELECT FROM payment_events p WHERE p.order_id = o.id)""",
    "an order has two dispatch jobs": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN dispatch_jobs j
        ON j.order_id = o.id GROUP BY o.id HAVING count(*) > 1) AS x""",
    "an order has two READY events": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN outbox_events e
        ON e.order_id = o.id GROUP BY o.id HAVING count(*) > 1) AS x""",
    "an offer was accepted after its end": """
        SELECT count(*) FROM checked o JOIN rider_offers r ON r.order_id = o.id
        WHERE r.status = 'ACCEPTED' AND r.responded_at >= r.expires_at""",
    "a finished job has an open or later offer": """
        SELECT count(*) FROM checked o JOIN dispatch_jobs j ON j.order_id = o.id
        JOIN rider_offers r ON r.order_id = o.id WHERE j.finished_at IS NOT NULL
        AND (r.status = 'PENDING' OR r.offered_at > j.finished_at)""",
    "a status was recorded twice": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN order_status_history h
        ON h.order_id = o.id GROUP BY o.id, h.new_status HAVING count(*) > 1) AS x""",
    # The first entry has no earlier status, and concat_ws leaves out what is missing.
    "a status change was not allowed": """
        SELECT count(*) FROM checked o JOIN order_status_history h ON h.order_id = o.id
        WHERE concat_ws(' to ', h.previous_status, h.new_status) NOT IN ('PLACED',
        'PLACED to ACCEPTED', 'ACCEPTED to READY', 'READY to PICKED_UP',
        'PICKED_UP to DELIVERED', 'PLACED to CANCELLED')""",
    "the history ends with another status": """
        SELECT count(*) FROM checked o WHERE o.current_status IS DISTINCT FROM
        (SELECT h.new_status FROM order_status_history h WHERE h.order_id = o.id
        ORDER BY h.changed_at DESC LIMIT 1)""",
    "an order was accepted before it was paid": """
        SELECT count(*) FROM checked o JOIN order_status_history h ON h.order_id = o.id
        WHERE h.new_status = 'ACCEPTED'
        AND (o.paid_at IS NULL OR h.changed_at < o.paid_at)""",
}

# The same about demonstrations. Ordinary orders belong to none, which is a scope too.
DEMO_INVARIANTS = {
    "an order belongs to people of another demonstration": """
        SELECT count(*) FROM checked o JOIN customers c ON c.id = o.customer_id
        JOIN restaurants r ON r.id = o.restaurant_id
        WHERE c.demo_session_id IS DISTINCT FROM o.demo_session_id
        OR r.demo_session_id IS DISTINCT FROM o.demo_session_id""",
    "an order was offered in another demonstration": """
        SELECT count(*) FROM checked o JOIN rider_offers f ON f.order_id = o.id
        JOIN riders r ON r.id = f.rider_id
        WHERE r.demo_session_id IS DISTINCT FROM o.demo_session_id""",
}

# The same about cancelled orders and their money.
REFUND_INVARIANTS = {
    "a paid order was cancelled without a refund": """
        SELECT count(*) FROM checked o WHERE o.current_status = 'CANCELLED'
        AND o.paid_at IS NOT NULL
        AND NOT EXISTS (SELECT FROM refunds r WHERE r.order_id = o.id)""",
    "an order that goes on has a refund": """
        SELECT count(*) FROM checked o JOIN refunds r ON r.order_id = o.id
        WHERE o.current_status <> 'CANCELLED'""",
    "an order has two refunds": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN refunds r
        ON r.order_id = o.id GROUP BY o.id HAVING count(*) > 1) AS x""",
    "the money of an order went back twice": """
        SELECT count(*) FROM (SELECT FROM checked o JOIN refunds r
        ON r.order_id = o.id JOIN refund_events e ON e.refund_id = r.id
        WHERE e.event_type = 'SUCCEEDED' GROUP BY o.id HAVING count(*) > 1) AS x""",
    "a refund has another amount than the payment": """
        SELECT count(*) FROM checked o JOIN refunds r ON r.order_id = o.id
        JOIN payment_events p ON p.order_id = o.id WHERE p.amount <> r.amount""",
    "an order and its refund disagree": """
        SELECT count(*) FROM checked o
        WHERE EXISTS (SELECT FROM refunds r WHERE r.order_id = o.id)
        AND NOT EXISTS (SELECT FROM refunds r WHERE r.order_id = o.id
        AND o.payment_status = CASE WHEN r.refunded_at IS NOT NULL THEN 'REFUNDED'
        WHEN r.failed_at IS NOT NULL THEN 'REFUND_FAILED' ELSE 'REFUND_PENDING' END)""",
    "a refund is finished without a record of its success": """
        SELECT count(*) FROM checked o JOIN refunds r ON r.order_id = o.id
        WHERE r.refunded_at IS NOT NULL AND NOT EXISTS (SELECT FROM refund_events e
        WHERE e.refund_id = r.id AND e.event_type = 'SUCCEEDED')""",
    "a cancelled order was sent to riders": """
        SELECT count(*) FROM checked o WHERE o.current_status = 'CANCELLED'
        AND (o.rider_id IS NOT NULL
        OR EXISTS (SELECT FROM outbox_events e WHERE e.order_id = o.id)
        OR EXISTS (SELECT FROM dispatch_jobs j WHERE j.order_id = o.id)
        OR EXISTS (SELECT FROM rider_offers f WHERE f.order_id = o.id))""",
    # The backend asks the clock first and writes the history a few milliseconds later.
    # An acceptance just before the deadline can therefore have a time just after it.
    "an order was accepted after its deadline": """
        SELECT count(*) FROM checked o JOIN order_status_history h ON h.order_id = o.id
        WHERE h.new_status = 'ACCEPTED'
        AND h.changed_at >= o.acceptance_deadline + interval '1 second'""",
    "an order timed out before its deadline": """
        SELECT count(*) FROM checked o
        WHERE o.cancellation_reason = 'RESTAURANT_ACCEPTANCE_TIMEOUT'
        AND (o.acceptance_deadline IS NULL
        OR o.cancelled_at < o.acceptance_deadline)""",
}


# Checks all guarantees at once.
async def find_violations(
    database: asyncpg.Connection, since: datetime | None = None
) -> dict[str, int]:
    """Return the guarantees that are broken right now, and how often.

    Args:
        database: Direct connection to the load test database.
        since: Only orders placed since then. During a test, a look at the complete
            past would cost PostgreSQL more than the workload itself. All orders when
            omitted.
    """
    since = since or datetime(1970, 1, 1, tzinfo=UTC)
    rules = INVARIANTS
    # An older version of the application, for a comparison, may not know
    # demonstrations.
    if await database.fetchval("SELECT to_regclass('demo_sessions') IS NOT NULL"):
        rules = rules | DEMO_INVARIANTS
    # Nor does it have to know refunds.
    if await database.fetchval("SELECT to_regclass('refunds') IS NOT NULL"):
        rules = rules | REFUND_INVARIANTS
    violations = {}
    for name, query in rules.items():
        checked = "WITH checked AS (SELECT * FROM orders WHERE created_at >= $1) "
        if "checked" not in query:
            number = await database.fetchval(query)
        else:
            number = await database.fetchval(checked + query, since)
        if number:
            violations[name] = number
    return violations


# Measures how much work is waiting.
async def read_backlog(
    database: asyncpg.Connection, redis: Redis, settings: Settings
) -> dict[str, float | None]:
    """Return the length of every queue between READY and a rider.

    Args:
        database: Direct connection to the load test database.
        redis: Client for the Redis of the load tests.
        settings: Settings of the test run.
    """
    row = await database.fetchrow("""
        SELECT
          (SELECT count(*) FROM outbox_events
             WHERE published_at IS NULL AND rejected_at IS NULL) AS outbox_events,
          (SELECT coalesce(extract(epoch FROM clock_timestamp() - min(created_at)), 0)
             FROM outbox_events WHERE published_at IS NULL AND rejected_at IS NULL
          )::float AS oldest_outbox_event_seconds,
          (SELECT count(*) FROM dispatch_jobs WHERE finished_at IS NULL)
             AS unfinished_jobs,
          (SELECT count(*) FROM dispatch_jobs WHERE finished_at IS NULL
             AND available_at <= clock_timestamp()) AS due_jobs,
          (SELECT count(*) FROM rider_offers WHERE status = 'PENDING') AS open_offers
        """)
    backlog: dict[str, float | None] = dict(row)
    key = f"{settings.redis_key_prefix}:{settings.dispatch_stream_name}"
    backlog |= {"stream_lag": None, "unconfirmed_messages": None}
    try:
        for group in await redis.xinfo_groups(key):
            backlog["stream_lag"] = group["lag"]
            backlog["unconfirmed_messages"] = group["pending"]
    except ResponseError:
        pass  # Nothing has been published yet.
    except RedisError:
        pass  # Redis is down on purpose. Unknown is not zero.
    return backlog


# Measures every step from READY to the assignment.
async def measure_dispatch(
    database: asyncpg.Connection, start: datetime, end: datetime
) -> dict[str, dict[str, float | int | None]]:
    """Return how long the steps of the dispatch took, in milliseconds.

    All times were written by the clock of PostgreSQL, so they can be compared.

    Args:
        database: Direct connection to the load test database.
        start: Only orders that became READY from this time on.
        end: Only orders that became READY before this time.
    """
    result = {}
    # A history entry and its event belong to one transaction and have one time.
    steps = {
        "READY to published in Redis": "e.published_at - e.created_at",
        "published to job saved": "greatest(j.created_at - e.published_at, '0')",
        "job saved to first offer": "f.offered_at - j.created_at",
        "READY to first offer": "f.offered_at - e.created_at",
        "winning offer to acceptance (includes thinking)": "a.responded_at"
        " - a.offered_at",
        "READY to assignment (includes thinking)": "a.responded_at - e.created_at",
    }
    for name, expression in steps.items():
        row = await database.fetchrow(
            f"""
            WITH times AS (
              SELECT extract(epoch FROM {expression}) * 1000 AS ms
              FROM outbox_events e
              JOIN orders o ON o.id = e.order_id
              LEFT JOIN dispatch_jobs j ON j.order_id = o.id
              LEFT JOIN LATERAL (SELECT min(offered_at) AS offered_at
                FROM rider_offers WHERE order_id = o.id) f ON true
              LEFT JOIN rider_offers a ON a.order_id = o.id AND a.status = 'ACCEPTED'
              WHERE e.created_at >= $1 AND e.created_at < $2
                AND o.idempotency_key NOT LIKE '{SEED_PREFIX}%'
            )
            SELECT count(ms) AS count, avg(ms) AS mean,
              percentile_cont(0.50) WITHIN GROUP (ORDER BY ms) AS p50,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS p95,
              percentile_cont(0.99) WITHIN GROUP (ORDER BY ms) AS p99,
              max(ms) AS max
            FROM times
            """,
            start,
            end,
        )
        result[name] = {
            key: value if value is None or key == "count" else round(float(value), 1)
            for key, value in row.items()
        }
    return result


# Compares the workload with the database.
async def count_orders(database: asyncpg.Connection) -> dict[str, Any]:
    """Return how far the orders of the workload came, as PostgreSQL knows it.

    Args:
        database: Direct connection to the load test database.
    """
    row = await database.fetchrow(
        """
        SELECT count(*) AS created,
          count(*) FILTER (WHERE paid_at IS NOT NULL) AS paid,
          count(*) FILTER (WHERE current_status IN ('READY', 'PICKED_UP', 'DELIVERED'))
            AS ready,
          count(*) FILTER (WHERE rider_id IS NOT NULL) AS assigned,
          count(*) FILTER (WHERE current_status = 'DELIVERED') AS delivered,
          count(*) FILTER (WHERE current_status = 'CANCELLED') AS cancelled,
          count(*) FILTER (WHERE current_status NOT IN ('DELIVERED', 'CANCELLED'))
            AS unfinished,
          count(*) FILTER (WHERE current_status = 'READY'
            AND dispatch_status = 'NOT_STARTED') AS waiting_for_a_job
        FROM orders WHERE idempotency_key NOT LIKE $1
        """,
        f"{SEED_PREFIX}%",
    )
    offers = await database.fetch(
        """
        SELECT r.status, count(*) FROM rider_offers r JOIN orders o ON o.id = r.order_id
        WHERE o.idempotency_key NOT LIKE $1 GROUP BY r.status ORDER BY r.status
        """,
        f"{SEED_PREFIX}%",
    )
    return dict(row) | {"offers": {name: number for name, number in offers}}


# Lists the queries that cost PostgreSQL the most.
async def read_top_queries(
    database: asyncpg.Connection, limit: int = 15
) -> list[dict[str, Any]]:
    """Return the most expensive queries since the last reset.

    Queries of the harness itself are left out: they contain a comment or belong to
    checks that only it runs.

    Args:
        database: Direct connection to the load test database.
        limit: Number of queries.
    """
    rows = await database.fetch(
        """
        SELECT calls, total_exec_time::float AS total_ms, mean_exec_time::float
          AS mean_ms, max_exec_time::float AS max_ms, rows,
          (shared_blks_hit + shared_blks_read)::float / calls AS pages_per_call,
          left(regexp_replace(query, '\\s+', ' ', 'g'), 1500) AS query
        FROM pg_stat_statements
        WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
        ORDER BY total_exec_time DESC LIMIT $1
        """,
        limit,
    )
    return [
        {
            key: round(value, 3) if isinstance(value, float) else value
            for key, value in row.items()
        }
        for row in rows
    ]
