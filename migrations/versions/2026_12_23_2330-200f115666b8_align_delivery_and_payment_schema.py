"""align delivery and payment schema

Revision ID: 200f115666b8
Revises: 35dac42b5e49
Create Date: 2026-12-23 23:30:44.095000+00:00

Drafted by autogenerate, then completed by hand: Alembic does not detect
changes to CHECK constraints or convert existing values.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "200f115666b8"
down_revision: str | Sequence[str] | None = "35dac42b5e49"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUSES = (
    "'CREATED', 'SEARCHING_RIDER', 'RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED', "
    "'CANCELLED', 'DISPATCH_FAILED'"
)
NEW_STATUSES = (
    "'PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED'"
)


# Stops the migration if it would have to guess what existing orders mean.
def refuse_if_orders_exist() -> None:
    """Raise a database error when the orders table is not empty.

    Old and new statuses do not correspond one to one, and old orders have no
    total or customer record. A person has to decide how to convert them.

    The check is SQL rather than Python so that it is also included in the
    script produced by ``alembic upgrade --sql``.
    """
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM orders) THEN
                RAISE EXCEPTION 'orders is not empty: decide how to convert '
                    'existing orders before running this migration';
            END IF;
        END $$
        """
    )


# Replaces the list of allowed order statuses wherever one is stored.
def replace_order_status_checks(statuses: str) -> None:
    """Recreate the CHECK constraints that list the order statuses.

    Args:
        statuses: Allowed values, written as a SQL list without parentheses.
    """
    for table, column in (
        ("orders", "current_status"),
        ("order_status_history", "previous_status"),
        ("order_status_history", "new_status"),
    ):
        # op.f marks a complete name, so no prefix is added to it.
        name = op.f(f"ck_{table}_{column}")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"{column} IN ({statuses})")


# Applies this schema change.
def upgrade() -> None:
    """Add customers, payments, dispatch status and rider capacity."""
    refuse_if_orders_exist()

    # --- Customers ---
    op.create_table(
        "customers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customers")),
    )
    # PostgreSQL does not convert text to UUID unless told how.
    op.alter_column(
        "orders",
        "customer_id",
        existing_type=sa.String(length=64),
        type_=sa.Uuid(),
        existing_nullable=False,
        postgresql_using="customer_id::uuid",
    )
    op.create_foreign_key(
        op.f("fk_orders_customer_id_customers"),
        "orders",
        "customers",
        ["customer_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # --- Rider capacity instead of one active order ---
    op.add_column(
        "riders",
        sa.Column("capacity", sa.Integer(), server_default=sa.text("3"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_riders_capacity_range"), "riders", "capacity BETWEEN 1 AND 3"
    )
    op.drop_index("uq_orders_rider_id_active", table_name="orders")
    op.create_index(
        "ix_orders_rider_id_active",
        "orders",
        ["rider_id"],
        postgresql_where=sa.text(
            "rider_id IS NOT NULL AND current_status IN ('READY', 'PICKED_UP')"
        ),
    )

    # --- Order lifecycle ---
    replace_order_status_checks(NEW_STATUSES)
    op.alter_column("orders", "current_status", server_default="PLACED")

    # --- Dispatch and payment state ---
    op.add_column(
        "orders",
        sa.Column(
            "dispatch_status",
            sa.String(length=32),
            server_default="NOT_STARTED",
            nullable=False,
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "payment_status",
            sa.String(length=32),
            server_default="PENDING",
            nullable=False,
        ),
    )
    op.add_column("orders", sa.Column("paid_at", sa.DateTime(timezone=True)))
    # No default is needed for a required column because the table is empty.
    op.add_column(
        "orders",
        sa.Column("total_amount", sa.Numeric(precision=10, scale=2), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_orders_dispatch_status"),
        "orders",
        "dispatch_status IN ('NOT_STARTED', 'SEARCHING', 'OFFER_PENDING', "
        "'ASSIGNED', 'FAILED', 'COMPLETED', 'CANCELLED')",
    )
    op.create_check_constraint(
        op.f("ck_orders_payment_status"),
        "orders",
        "payment_status IN ('PENDING', 'SUCCEEDED')",
    )
    op.create_check_constraint(
        op.f("ck_orders_total_amount_range"),
        "orders",
        "total_amount BETWEEN 0 AND 99999999.99",
    )
    op.create_check_constraint(
        op.f("ck_orders_paid_at_matches_payment_status"),
        "orders",
        "(payment_status = 'SUCCEEDED') = (paid_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_orders_paid_before_acceptance"),
        "orders",
        "current_status IN ('PLACED', 'CANCELLED') OR payment_status = 'SUCCEEDED'",
    )
    # Assignment is now recorded by dispatch_status, not current_status.
    op.drop_constraint(
        op.f("ck_orders_rider_present_when_assigned"), "orders", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_orders_rider_present_when_assigned"),
        "orders",
        "dispatch_status NOT IN ('ASSIGNED', 'COMPLETED') OR rider_id IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_orders_dispatch_matches_current_status"),
        "orders",
        "CASE current_status "
        "WHEN 'PLACED' THEN dispatch_status = 'NOT_STARTED' "
        "WHEN 'ACCEPTED' THEN dispatch_status = 'NOT_STARTED' "
        "WHEN 'READY' THEN dispatch_status IN "
        "('NOT_STARTED', 'SEARCHING', 'OFFER_PENDING', 'FAILED', 'ASSIGNED') "
        "WHEN 'PICKED_UP' THEN dispatch_status = 'ASSIGNED' "
        "WHEN 'DELIVERED' THEN dispatch_status = 'COMPLETED' "
        "ELSE TRUE END",
    )

    # --- Payment events ---
    op.create_table(
        "payment_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("external_event_id", sa.String(length=255), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("amount", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "processed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount BETWEEN 0 AND 99999999.99",
            name=op.f("ck_payment_events_amount_range"),
        ),
        sa.CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_payment_events_request_fingerprint_sha256"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_payment_events_order_id_orders"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_events")),
        sa.UniqueConstraint(
            "external_event_id", name=op.f("uq_payment_events_external_event_id")
        ),
    )
    op.create_index("ix_payment_events_order_id", "payment_events", ["order_id"])


# Reverses this schema change.
def downgrade() -> None:
    """Return to the Task 02 schema. Deletes all customers and capacities."""
    refuse_if_orders_exist()

    op.drop_table("payment_events")

    # Dropping a column would silently drop its constraints too, but naming
    # them keeps this an exact mirror of the upgrade.
    for name in (
        "dispatch_matches_current_status",
        "rider_present_when_assigned",
        "paid_before_acceptance",
        "paid_at_matches_payment_status",
        "total_amount_range",
        "payment_status",
        "dispatch_status",
    ):
        op.drop_constraint(op.f(f"ck_orders_{name}"), "orders", type_="check")
    for column in ("total_amount", "paid_at", "payment_status", "dispatch_status"):
        op.drop_column("orders", column)

    op.alter_column("orders", "current_status", server_default="CREATED")
    replace_order_status_checks(OLD_STATUSES)
    op.create_check_constraint(
        op.f("ck_orders_rider_present_when_assigned"),
        "orders",
        "current_status NOT IN ('RIDER_ASSIGNED', 'PICKED_UP', 'DELIVERED') "
        "OR rider_id IS NOT NULL",
    )

    op.drop_index("ix_orders_rider_id_active", table_name="orders")
    op.create_index(
        "uq_orders_rider_id_active",
        "orders",
        ["rider_id"],
        unique=True,
        postgresql_where=sa.text("current_status IN ('RIDER_ASSIGNED', 'PICKED_UP')"),
    )
    op.drop_constraint(op.f("ck_riders_capacity_range"), "riders", type_="check")
    op.drop_column("riders", "capacity")

    op.drop_constraint(
        op.f("fk_orders_customer_id_customers"), "orders", type_="foreignkey"
    )
    op.alter_column(
        "orders",
        "customer_id",
        existing_type=sa.Uuid(),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    op.drop_table("customers")
