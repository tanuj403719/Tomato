"""Tests of the rules that every load test and every browser test checks at its end.

"No violations" is only worth something if each rule would notice its violation. So
every rule is broken here on purpose, in a database that only these tests use.
PostgreSQL prevents some violations by itself. For those, its constraint is removed
first. Nothing is ever committed, so each test begins with the same correct data.
"""

import uuid
from collections.abc import AsyncIterator, Iterator

import asyncpg
import pytest
from alembic import command
from sqlalchemy import URL

from load_testing.checks import (
    DEMO_INVARIANTS,
    INVARIANTS,
    REFUND_INVARIANTS,
    find_violations,
)
from load_testing.seeding import Progress, SeedOrder, seed_orders
from tests.integration.database import alembic_config, temporary_database

# The only finished order. Two others are on their way with the same rider.
FINISHED = "(SELECT id FROM orders WHERE current_status = 'DELIVERED')"
OTHER_RIDER = "(SELECT id FROM riders WHERE name = 'Other rider')"
DEMO = "(SELECT id FROM demo_sessions)"
# The only order that its restaurant has rejected. The money is back.
CANCELLED = "(SELECT id FROM orders WHERE current_status = 'CANCELLED')"

# Rule, and the statements that break it and no other one.
DAMAGES = [
    (
        "an order has two accepted offers",
        [
            "DROP INDEX uq_rider_offers_order_id_accepted",
            f"""INSERT INTO rider_offers
            (id, order_id, rider_id, status, offered_at, expires_at, responded_at)
            SELECT gen_random_uuid(), order_id, rider_id, status, offered_at,
            expires_at, responded_at FROM rider_offers WHERE order_id = {FINISHED}""",
        ],
    ),
    (
        "the assigned rider is not the one who accepted",
        [f"UPDATE orders SET rider_id = {OTHER_RIDER} WHERE id = {FINISHED}"],
    ),
    ("a rider carries more orders than allowed", ["UPDATE riders SET capacity = 1"]),
    (
        "one key created two orders",
        [
            "ALTER TABLE orders DROP CONSTRAINT uq_orders_customer_id_idempotency_key",
            (
                "UPDATE orders SET idempotency_key = 'k' "
                "WHERE current_status = 'PICKED_UP'"
            ),
        ],
    ),
    (
        "an order was paid twice",
        [
            f"""INSERT INTO payment_events (id, external_event_id, order_id, event_type,
            amount, request_fingerprint) SELECT gen_random_uuid(), 'another', order_id,
            event_type, amount, request_fingerprint FROM payment_events
            WHERE order_id = {FINISHED}"""
        ],
    ),
    (
        "an order is paid without a payment event",
        [f"DELETE FROM payment_events WHERE order_id = {FINISHED}"],
    ),
    (
        "an order has two dispatch jobs",
        [
            """ALTER TABLE dispatch_jobs DROP CONSTRAINT uq_dispatch_jobs_order_id,
            DROP CONSTRAINT uq_dispatch_jobs_event_id""",
            f"""INSERT INTO dispatch_jobs (id, order_id, event_id, finished_at)
            SELECT gen_random_uuid(), order_id, event_id, finished_at
            FROM dispatch_jobs WHERE order_id = {FINISHED}""",
        ],
    ),
    (
        "an order has two READY events",
        [
            f"""INSERT INTO outbox_events (id, order_id, event_type, payload)
            SELECT gen_random_uuid(), order_id, event_type, payload
            FROM outbox_events WHERE order_id = {FINISHED}"""
        ],
    ),
    (
        "an offer was accepted after its end",
        [
            (
                "UPDATE rider_offers SET responded_at = expires_at "
                f"WHERE order_id = {FINISHED}"
            )
        ],
    ),
    (
        "a finished job has an open or later offer",
        [
            f"""INSERT INTO rider_offers
            (id, order_id, rider_id, offered_at, expires_at)
            SELECT gen_random_uuid(), order_id, {OTHER_RIDER}, offered_at, expires_at
            FROM rider_offers WHERE order_id = {FINISHED}"""
        ],
    ),
    (
        "a finished job has an open or later offer",
        [
            f"""UPDATE rider_offers SET offered_at = responded_at + interval '1 second'
            WHERE order_id = {FINISHED}"""
        ],
    ),
    (
        "a status was recorded twice",
        [
            f"""INSERT INTO order_status_history
            (id, order_id, previous_status, new_status, changed_at)
            SELECT gen_random_uuid(), order_id, previous_status, new_status, changed_at
            FROM order_status_history
            WHERE new_status = 'READY' AND order_id = {FINISHED}"""
        ],
    ),
    (
        "a status change was not allowed",
        [
            f"""UPDATE order_status_history SET previous_status = 'PLACED'
            WHERE new_status = 'READY' AND order_id = {FINISHED}"""
        ],
    ),
    (
        "the history ends with another status",
        ["DELETE FROM order_status_history WHERE new_status = 'DELIVERED'"],
    ),
    (
        "an order was accepted before it was paid",
        [f"UPDATE orders SET paid_at = now() WHERE id = {FINISHED}"],
    ),
    (
        "an order belongs to people of another demonstration",
        [f"UPDATE customers SET demo_session_id = {DEMO}"],
    ),
    (
        "an order belongs to people of another demonstration",
        [f"UPDATE restaurants SET demo_session_id = {DEMO}"],
    ),
    (
        "an order was offered in another demonstration",
        [f"UPDATE riders SET demo_session_id = {DEMO}"],
    ),
    (
        "a paid order was cancelled without a refund",
        ["DELETE FROM refund_events", "DELETE FROM refunds"],
    ),
    (
        "an order that goes on has a refund",
        [
            f"""INSERT INTO refunds
            (id, order_id, amount, reason, provider_reference, refunded_at)
            SELECT gen_random_uuid(), {FINISHED}, amount, reason, 'x', refunded_at
            FROM refunds""",
            """INSERT INTO refund_events (id, refund_id, event_type)
            SELECT gen_random_uuid(), id, 'SUCCEEDED' FROM refunds
            WHERE provider_reference = 'x'""",
            # Only this rule is meant to notice it, so order and refund must agree.
            """ALTER TABLE orders DROP CONSTRAINT ck_orders_cancelled_means_refund,
            DROP CONSTRAINT ck_orders_paid_before_acceptance""",
            f"""UPDATE orders SET payment_status = 'REFUNDED', refunded_at = now()
            WHERE id = {FINISHED}""",
        ],
    ),
    (
        "an order has two refunds",
        [
            "ALTER TABLE refunds DROP CONSTRAINT uq_refunds_order_id",
            """INSERT INTO refunds (id, order_id, amount, reason)
            SELECT gen_random_uuid(), order_id, amount, reason FROM refunds""",
        ],
    ),
    (
        "the money of an order went back twice",
        [
            "DROP INDEX uq_refund_events_refund_id_succeeded",
            """INSERT INTO refund_events (id, refund_id, event_type)
            SELECT gen_random_uuid(), id, 'SUCCEEDED' FROM refunds""",
        ],
    ),
    (
        "a refund has another amount than the payment",
        ["UPDATE refunds SET amount = amount + 1"],
    ),
    (
        "an order and its refund disagree",
        [
            f"""UPDATE orders SET payment_status = 'REFUND_PENDING', refunded_at = NULL
            WHERE id = {CANCELLED}"""
        ],
    ),
    (
        "a refund is finished without a record of its success",
        ["DELETE FROM refund_events WHERE event_type = 'SUCCEEDED'"],
    ),
    (
        "a cancelled order was sent to riders",
        [
            f"""INSERT INTO outbox_events (id, order_id, event_type, payload)
            VALUES (gen_random_uuid(), {CANCELLED}, 'X', '{{}}')"""
        ],
    ),
    (
        "an order was accepted after its deadline",
        [
            f"""UPDATE orders SET acceptance_deadline = (SELECT
            changed_at - interval '1 second' FROM order_status_history
            WHERE order_id = orders.id
            AND new_status = 'ACCEPTED') WHERE id = {FINISHED}"""
        ],
    ),
    (
        "an order timed out before its deadline",
        [
            f"""UPDATE orders SET rejection_reason = NULL,
            cancellation_reason = 'RESTAURANT_ACCEPTANCE_TIMEOUT'
            WHERE id = {CANCELLED}"""
        ],
    ),
]


# Creates a database whose constraints may be removed.
@pytest.fixture(scope="module")
def own_database() -> Iterator[URL]:
    """Yield the URL of a migrated database that no other test uses."""
    with temporary_database() as url:
        command.upgrade(alembic_config(url), "head")
        yield url


# Provides correct orders that can be damaged.
@pytest.fixture
async def database(own_database: URL) -> AsyncIterator[asyncpg.Connection]:
    """Yield a connection whose transaction contains four correct orders.

    Args:
        own_database: URL of the database.
    """
    url = own_database.set(drivername="postgresql")
    connection = await asyncpg.connect(url.render_as_string(hide_password=False))
    transaction = connection.transaction()
    await transaction.start()
    customer, restaurant, rider, other, demo = (uuid.uuid4() for _ in range(5))
    await connection.execute(
        "INSERT INTO customers (id, name) VALUES ($1, 'C')", customer
    )
    await connection.execute(
        "INSERT INTO restaurants (id, name, address, latitude, longitude) "
        "VALUES ($1, 'R', '1 Rule Street', 28.6, 77.0)",
        restaurant,
    )
    await connection.execute(
        "INSERT INTO riders (id, name) VALUES ($1, 'Rider'), ($2, 'Other rider')",
        rider,
        other,
    )
    await connection.execute(
        "INSERT INTO demo_sessions (id, expires_at) VALUES ($1, now())", demo
    )
    orders = [
        SeedOrder(customer, restaurant, rider, uuid.uuid4(), uuid.uuid4())
        for _ in range(3)
    ]
    await seed_orders(connection, orders[:1], Progress.DELIVERED)
    await seed_orders(connection, orders[1:], Progress.PICKED_UP)
    await add_rejected_order(connection, customer, restaurant)
    yield connection
    await transaction.rollback()
    await connection.close()


# Adds an order that did not work out.
async def add_rejected_order(
    connection: asyncpg.Connection, customer: uuid.UUID, restaurant: uuid.UUID
) -> None:
    """Save a paid order that was rejected in time, and whose money is back.

    Args:
        connection: Connection to the database.
        customer: Who ordered it.
        restaurant: Who rejected it.
    """
    order, refund = uuid.uuid4(), uuid.uuid4()
    await connection.execute(
        """
        INSERT INTO orders (id, customer_id, restaurant_id, delivery_address,
          delivery_latitude, delivery_longitude, total_amount, idempotency_key,
          request_fingerprint, current_status, payment_status, dispatch_status, paid_at,
          acceptance_deadline, cancelled_at, cancellation_reason, rejection_reason,
          refunded_at)
        VALUES ($1, $2, $3, '2 Rule Street', 28.6, 77.0, 500, 'rejected',
          repeat('a', 64), 'CANCELLED', 'REFUNDED', 'CANCELLED',
          now() - interval '30 seconds', now() + interval '90 seconds', now(),
          'RESTAURANT_REJECTED', 'KITCHEN_TOO_BUSY', now())
        """,
        order,
        customer,
        restaurant,
    )
    await connection.execute(
        """
        INSERT INTO payment_events (id, external_event_id, order_id, event_type, amount,
          request_fingerprint)
        VALUES (gen_random_uuid(), 'rejected', $1, 'payment.succeeded', 500,
          repeat('b', 64))
        """,
        order,
    )
    await connection.execute(
        """
        INSERT INTO order_status_history
          (id, order_id, previous_status, new_status, changed_at)
        VALUES (gen_random_uuid(), $1, NULL, 'PLACED', now() - interval '1 minute'),
          (gen_random_uuid(), $1, 'PLACED', 'CANCELLED', now())
        """,
        order,
    )
    await connection.execute(
        """
        INSERT INTO refunds
          (id, order_id, amount, reason, provider_reference, refunded_at)
        VALUES ($1, $2, 500, 'RESTAURANT_REJECTED', 'receipt', now())
        """,
        refund,
        order,
    )
    await connection.execute(
        """
        INSERT INTO refund_events (id, refund_id, event_type)
        VALUES (gen_random_uuid(), $1, 'REQUESTED'),
          (gen_random_uuid(), $1, 'SUCCEEDED')
        """,
        refund,
    )


# Checks the checks.
@pytest.mark.parametrize(("rule", "statements"), DAMAGES)
async def test_every_rule_notices_its_violation(
    database: asyncpg.Connection, rule: str, statements: list[str]
) -> None:
    """Correct orders break no rule, and a damage breaks exactly the expected one."""
    assert await find_violations(database) == {}
    for statement in statements:
        await database.execute(statement)
    assert list(await find_violations(database)) == [rule]


# Checks that nobody adds a rule without trying it.
def test_no_rule_is_forgotten() -> None:
    """There is a damage for every rule."""
    assert {rule for rule, _ in DAMAGES} == (
        INVARIANTS.keys() | DEMO_INVARIANTS.keys() | REFUND_INVARIANTS.keys()
    )


# Checks the comparison with an earlier version of the application.
async def test_an_earlier_version_can_be_checked(
    database: asyncpg.Connection,
) -> None:
    """The other rules still work if there are no demonstrations and no refunds."""
    await database.execute("DROP TABLE refund_events, refunds")
    for table in ("customers", "restaurants", "riders", "orders"):
        await database.execute(f"ALTER TABLE {table} DROP COLUMN demo_session_id")
    await database.execute("DROP TABLE demo_sessions")
    assert await find_violations(database) == {}
    await database.execute("UPDATE riders SET capacity = 1")
    assert list(await find_violations(database)) == [
        "a rider carries more orders than allowed"
    ]
