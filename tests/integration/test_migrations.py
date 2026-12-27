"""Tests of the Alembic migrations on a separate, empty database."""

import asyncio
from typing import Any

import pytest
from alembic import command
from sqlalchemy import URL, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401  Registers every table in Base.metadata.
from app.db.base import Base
from tests.integration.database import alembic_config, temporary_database

pytestmark = pytest.mark.integration

TASK_02_REVISION = "35dac42b5e49"
TASK_02B_REVISION = "200f115666b8"
TASK_03_REVISION = "f38d714d3477"
# The release before demonstrations were separated from each other.
TASK_12_REVISION = "c5d2a8e6f314"
# The release before restaurants had a time limit.
TASK_15_REVISION = "d7e4b91c3a58"

# Columns that newer migrations have added to existing tables, as an array in SQL.
NEW_COLUMNS = (
    "ARRAY['demo_session_id', 'home_address', 'home_latitude', 'home_longitude', "
    "'acceptance_deadline', 'cancelled_at', 'cancellation_reason', "
    "'rejection_reason', 'refunded_at']"
)

# Describes every column, constraint and index as text.
SCHEMA_QUERY = text(
    """
    SELECT format('column %s.%s %s null=%s default=%s', table_name, column_name,
                  data_type, is_nullable, column_default)
    FROM information_schema.columns WHERE table_schema = 'public'
    UNION ALL
    SELECT format('constraint %s %s', conname, pg_get_constraintdef(oid))
    FROM pg_constraint WHERE connamespace = 'public'::regnamespace
    UNION ALL
    SELECT format('index %s', indexdef) FROM pg_indexes WHERE schemaname = 'public'
    """
)


# Reads the structure of a database.
async def read_schema(url: URL) -> set[str]:
    """Describe the schema of a database.

    Args:
        url: Database to inspect.

    Returns:
        One line of text per column, constraint and index, leaving out
        Alembic's own version table.
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            lines = await connection.scalars(SCHEMA_QUERY)
            return {line for line in lines if "alembic_version" not in line}
    finally:
        await engine.dispose()


# Runs SQL that a test needs as preparation.
async def execute_sql(url: URL, *statements: str) -> None:
    """Execute statements and commit them together.

    Args:
        url: Database to use.
        *statements: SQL to execute in order.
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for statement in statements:
                await connection.execute(text(statement))
    finally:
        await engine.dispose()


# Reads one value from a database.
async def read_value(url: URL, query: str) -> Any:
    """Return the first column of the first row of a query.

    Args:
        url: Database to use.
        query: SQL query.
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            return await connection.scalar(text(query))
    finally:
        await engine.dispose()


# Creates tables directly from the models, for comparison only.
async def create_tables_from_models(url: URL) -> None:
    """Build the schema without migrations.

    The application never does this. Here it shows what the models describe.

    Args:
        url: Empty temporary database.
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


# The tests below are not async, because Alembic starts its own event loop.


# Checks that every migration can be applied, undone and applied again.
def test_upgrade_downgrade_and_reupgrade() -> None:
    """Going down returns to the exact earlier schema, and up restores it."""
    with temporary_database() as url:
        config = alembic_config(url)

        command.upgrade(config, TASK_02_REVISION)
        task_02_schema = asyncio.run(read_schema(url))
        command.upgrade(config, "head")
        latest_schema = asyncio.run(read_schema(url))
        assert task_02_schema
        assert latest_schema != task_02_schema

        command.downgrade(config, TASK_02_REVISION)
        assert asyncio.run(read_schema(url)) == task_02_schema

        command.upgrade(config, "head")
        assert asyncio.run(read_schema(url)) == latest_schema

        command.downgrade(config, "base")
        assert asyncio.run(read_schema(url)) == set()


# Checks that the models and the migrations describe the same database.
def test_migrations_match_models() -> None:
    """Every column, default, index and CHECK constraint is identical.

    Alembic's own comparison overlooks CHECK constraints, so a new status that
    is missing from the migrations would otherwise go unnoticed.
    """
    with temporary_database() as migrated, temporary_database() as from_models:
        command.upgrade(alembic_config(migrated), "head")
        asyncio.run(create_tables_from_models(from_models))

        assert asyncio.run(read_schema(migrated)) == asyncio.run(
            read_schema(from_models)
        )


# Checks that data with an unambiguous meaning survives.
def test_upgrade_keeps_existing_riders() -> None:
    """Riders from before the migration receive the default capacity."""
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_02_REVISION)
        asyncio.run(
            execute_sql(
                url, "INSERT INTO riders (id, name) VALUES (gen_random_uuid(), 'Asha')"
            )
        )

        command.upgrade(config, "head")

        query = "SELECT capacity FROM riders WHERE name = 'Asha'"
        assert asyncio.run(read_value(url, query)) == 3


# Checks that ambiguous data is never converted by guessing.
def test_upgrade_refuses_to_convert_existing_orders() -> None:
    """With orders present, the migration stops and changes nothing."""
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_02_REVISION)
        asyncio.run(
            execute_sql(
                url,
                "INSERT INTO restaurants (id, name, address, latitude, longitude) "
                "VALUES (gen_random_uuid(), 'Kitchen', 'Street', 28, 77)",
                "INSERT INTO orders (id, restaurant_id, customer_id, "
                "delivery_address, delivery_latitude, delivery_longitude, "
                "current_status, idempotency_key, request_fingerprint) "
                "SELECT gen_random_uuid(), id, 'customer-1', 'Street', 28, 77, "
                "'SEARCHING_RIDER', 'key-1', repeat('a', 64) FROM restaurants",
            )
        )
        schema_before = asyncio.run(read_schema(url))

        with pytest.raises(DBAPIError, match="orders is not empty"):
            command.upgrade(config, "head")

        assert asyncio.run(read_schema(url)) == schema_before
        query = "SELECT current_status FROM orders"
        assert asyncio.run(read_value(url, query)) == "SEARCHING_RIDER"


# Checks the rider rule against orders that already exist.
@pytest.mark.parametrize("has_rider", [False, True])
def test_rider_rule_checks_existing_orders(has_rider: bool) -> None:
    """A consistent order survives; a contradictory one stops the migration."""
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_02B_REVISION)
        rider_id = "(SELECT id FROM riders)" if has_rider else "NULL"
        asyncio.run(
            execute_sql(
                url,
                "INSERT INTO customers (id, name) VALUES (gen_random_uuid(), 'Ravi')",
                "INSERT INTO riders (id, name) VALUES (gen_random_uuid(), 'Asha')",
                "INSERT INTO restaurants (id, name, address, latitude, longitude) "
                "VALUES (gen_random_uuid(), 'Kitchen', 'Street', 28, 77)",
                "INSERT INTO orders (id, restaurant_id, customer_id, rider_id, "
                "delivery_address, delivery_latitude, delivery_longitude, "
                "total_amount, idempotency_key, request_fingerprint) "
                f"SELECT gen_random_uuid(), r.id, c.id, {rider_id}, 'Street', 28, "
                "77, 500, 'key-1', repeat('a', 64) FROM restaurants r, customers c",
            )
        )

        if has_rider:
            with pytest.raises(DBAPIError, match="rider_absent_until_assigned"):
                command.upgrade(config, "head")
        else:
            command.upgrade(config, "head")

        # The order is still there and unchanged in both cases.
        query = "SELECT rider_id IS NOT NULL FROM orders"
        assert asyncio.run(read_value(url, query)) is has_rider


# Checks that events written before the publisher existed are not lost.
def test_outbox_migration_keeps_pending_events() -> None:
    """A pending event can be claimed after going up, and survives going down."""
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_03_REVISION)
        asyncio.run(
            execute_sql(
                url,
                "INSERT INTO customers (id, name) VALUES (gen_random_uuid(), 'Ravi')",
                "INSERT INTO restaurants (id, name, address, latitude, longitude) "
                "VALUES (gen_random_uuid(), 'Kitchen', 'Street', 28, 77)",
                "INSERT INTO orders (id, restaurant_id, customer_id, "
                "delivery_address, delivery_latitude, delivery_longitude, "
                "total_amount, idempotency_key, request_fingerprint) "
                "SELECT gen_random_uuid(), r.id, c.id, 'Street', 28, 77, 500, "
                "'key-1', repeat('a', 64) FROM restaurants r, customers c",
                "INSERT INTO outbox_events (id, order_id, event_type, payload, "
                "created_at) SELECT gen_random_uuid(), id, 'EXAMPLE', '{\"a\": 1}', "
                "now() - interval '1 day' FROM orders",
            )
        )
        original_columns = (
            "SELECT concat_ws('|', id, order_id, event_type, payload, created_at, "
            "published_at, attempt_count) FROM outbox_events"
        )
        event_before = asyncio.run(read_value(url, original_columns))

        command.upgrade(config, "head")

        query = (
            "SELECT available_at = created_at AND "
            "num_nonnulls(claim_token, last_error, rejected_at) = 0 "
            "FROM outbox_events"
        )
        assert asyncio.run(read_value(url, query)) is True
        assert asyncio.run(read_value(url, original_columns)) == event_before

        command.downgrade(config, TASK_03_REVISION)
        assert asyncio.run(read_value(url, original_columns)) == event_before


# Checks the newest update with data in the tables, as on a real server.
def test_demo_migration_keeps_existing_rows() -> None:
    """Everything of the previous release survives, and that release still works.

    During an update, its programs may run for a moment longer. The same is true if the
    new release has to be replaced by the old one. They do not know the new column.
    """
    # Every row as JSON, without the columns that are new.
    all_rows = "SELECT jsonb_build_array({})::text".format(
        ", ".join(
            f"(SELECT jsonb_agg(to_jsonb(t) - {NEW_COLUMNS}) FROM {table} t)"
            for table in ("customers", "restaurants", "riders", "orders")
        )
    )
    # Written like the previous release does it: the new column is not mentioned.
    add_order = (
        "INSERT INTO orders (id, restaurant_id, customer_id, delivery_address, "
        "delivery_latitude, delivery_longitude, total_amount, idempotency_key, "
        "request_fingerprint) SELECT gen_random_uuid(), r.id, c.id, 'Street', 28, 77, "
        "500, '{}', repeat('a', 64) FROM restaurants r, customers c"
    )
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_12_REVISION)
        asyncio.run(
            execute_sql(
                url,
                "INSERT INTO customers (id, name) VALUES (gen_random_uuid(), 'Ravi')",
                "INSERT INTO riders (id, name) VALUES (gen_random_uuid(), 'Asha')",
                "INSERT INTO restaurants (id, name, address, latitude, longitude) "
                "VALUES (gen_random_uuid(), 'Kitchen', 'Street', 28, 77)",
                add_order.format("key-1"),
            )
        )
        before = asyncio.run(read_value(url, all_rows))
        assert "key-1" in before

        command.upgrade(config, "head")

        assert asyncio.run(read_value(url, all_rows)) == before
        asyncio.run(execute_sql(url, add_order.format("key-2")))
        ordinary = "SELECT count(*) FROM orders WHERE demo_session_id IS NULL"
        assert asyncio.run(read_value(url, ordinary)) == 2

        command.downgrade(config, TASK_12_REVISION)
        assert asyncio.run(read_value(url, "SELECT count(*) FROM orders")) == 2


# Checks the update that adds time limits and refunds, in both directions.
def test_refund_migration_never_times_out_old_orders() -> None:
    """Orders that were paid before the update get no deadline, and stay as they are.

    Going back is possible as well. The old release has no word for "refunded", so
    such an order becomes a paid one again, which it was.
    """
    with temporary_database() as url:
        config = alembic_config(url)
        command.upgrade(config, TASK_15_REVISION)
        asyncio.run(
            execute_sql(
                url,
                "INSERT INTO customers (id, name) VALUES (gen_random_uuid(), 'Ravi')",
                "INSERT INTO restaurants (id, name, address, latitude, longitude) "
                "VALUES (gen_random_uuid(), 'Kitchen', 'Street', 28, 77)",
                "INSERT INTO orders (id, restaurant_id, customer_id, delivery_address, "
                "delivery_latitude, delivery_longitude, total_amount, idempotency_key, "
                "request_fingerprint, payment_status, paid_at) "
                "SELECT gen_random_uuid(), r.id, c.id, 'Street', 28, 77, 500, 'key', "
                "repeat('a', 64), 'SUCCEEDED', now() - interval '1 day' "
                "FROM restaurants r, customers c",
            )
        )

        command.upgrade(config, "head")

        state = (
            "SELECT concat_ws(' ', current_status, payment_status, "
            "coalesce(acceptance_deadline::text, 'no deadline')) FROM orders"
        )
        assert asyncio.run(read_value(url, state)) == "PLACED SUCCEEDED no deadline"

        asyncio.run(
            execute_sql(
                url,
                "UPDATE orders SET current_status = 'CANCELLED', "
                "dispatch_status = 'CANCELLED', payment_status = 'REFUNDED', "
                "refunded_at = now(), cancelled_at = now(), "
                "cancellation_reason = 'RESTAURANT_ACCEPTANCE_TIMEOUT'",
            )
        )
        command.downgrade(config, TASK_15_REVISION)
        payment = "SELECT payment_status FROM orders"
        assert asyncio.run(read_value(url, payment)) == "SUCCEEDED"
