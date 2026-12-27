"""add restaurant timeout and refunds

Revision ID: e8f1a6c2d947
Revises: d7e4b91c3a58
Create Date: 2026-12-27 12:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "e8f1a6c2d947"
down_revision: str | Sequence[str] | None = "d7e4b91c3a58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REASONS = ("RESTAURANT_REJECTED", "RESTAURANT_ACCEPTANCE_TIMEOUT")
_REJECTIONS = (
    "ITEM_UNAVAILABLE",
    "KITCHEN_TOO_BUSY",
    "RESTAURANT_CLOSED",
    "TECHNICAL_PROBLEM",
)
_EVENTS = ("REQUESTED", "ATTEMPT_FAILED", "SUCCEEDED", "GAVE_UP", "RETRY_REQUESTED")
_ORDER_COLUMNS = (
    "acceptance_deadline",
    "cancelled_at",
    "cancellation_reason",
    "rejection_reason",
    "refunded_at",
)

# The rules that orders get now, besides the changed one about paid_at.
_NEW_ORDER_CHECKS = {
    "cancelled_means_refund": "payment_status = 'PENDING' "
    "OR (current_status = 'CANCELLED') = (payment_status <> 'SUCCEEDED')",
    "refunded_at_matches_payment_status": "(payment_status = 'REFUNDED') "
    "= (refunded_at IS NOT NULL)",
    "acceptance_deadline_after_payment": "acceptance_deadline IS NULL "
    "OR (paid_at IS NOT NULL AND acceptance_deadline > paid_at)",
    "cancellation_details_only_when_cancelled": "current_status = 'CANCELLED' "
    "OR num_nonnulls(cancelled_at, cancellation_reason) = 0",
    "rejection_reason_when_rejected": "(rejection_reason IS NOT NULL) "
    "= (cancellation_reason IS NOT DISTINCT FROM 'RESTAURANT_REJECTED')",
}


_HOME_COLUMNS = ("home_address", "home_latitude", "home_longitude")
_HOME_CHECKS = {
    "home_latitude_range": "home_latitude BETWEEN -90 AND 90",
    "home_longitude_range": "home_longitude BETWEEN -180 AND 180",
    "home_complete": "num_nonnulls(home_address, home_latitude, home_longitude) "
    "IN (0, 3)",
}


# Builds a text column that accepts only some values.
def _choice(values: Sequence[str], name: str) -> sa.Enum:
    """Return the same type as ``status_type`` in ``app/models/enums.py``.

    Args:
        values: Allowed values.
        name: Short name of the CHECK constraint.
    """
    return sa.Enum(
        *values, name=name, native_enum=False, create_constraint=True, length=32
    )


# Replaces the rules about the payment state.
def _set_payment_rules(states: Sequence[str], paid: str) -> None:
    """Allow a set of payment states, and say which of them mean "was paid".

    Args:
        states: Allowed values of ``payment_status``.
        paid: SQL condition that is true if the customer has paid at some time.
    """
    allowed = ", ".join(f"'{state}'" for state in states)
    checks = {
        "payment_status": f"payment_status IN ({allowed})",
        "paid_at_matches_payment_status": f"({paid}) = (paid_at IS NOT NULL)",
    }
    for name, condition in checks.items():
        op.drop_constraint(op.f(f"ck_orders_{name}"), "orders", type_="check")
        op.create_check_constraint(op.f(f"ck_orders_{name}"), "orders", condition)


# Applies this schema change.
def upgrade() -> None:
    """Add the time limit for restaurants, cancellations, refunds and home addresses.

    No existing row is changed. Orders that were paid before have no deadline, so none
    of them is cancelled when the new worker starts. New columns that may be empty and
    have no default need no rewrite of the table. PostgreSQL reads all orders once to
    check the new rules, which takes well below a second for some 100,000 orders.

    The upgrade stops, and changes nothing, if a paid order is already CANCELLED.
    Nothing in the application could create one, so a person would have to decide about
    its money.

    Stop the API and the workers of the older version first, or right after: they do not
    know the new payment states.
    """
    for column in (
        sa.Column("acceptance_deadline", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cancellation_reason",
            _choice(_REASONS, "cancellation_reason"),
            nullable=True,
        ),
        sa.Column(
            "rejection_reason", _choice(_REJECTIONS, "rejection_reason"), nullable=True
        ),
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("orders", column)
    _set_payment_rules(
        ("PENDING", "SUCCEEDED", "REFUND_PENDING", "REFUNDED", "REFUND_FAILED"),
        "payment_status <> 'PENDING'",
    )
    for name, condition in _NEW_ORDER_CHECKS.items():
        op.create_check_constraint(op.f(f"ck_orders_{name}"), "orders", condition)
    op.create_index(
        "ix_orders_acceptance_deadline_waiting",
        "orders",
        ["acceptance_deadline"],
        postgresql_where=sa.text(
            "acceptance_deadline IS NOT NULL AND current_status = 'PLACED'"
        ),
    )

    for column in (
        sa.Column("home_address", sa.String(500), nullable=True),
        sa.Column("home_latitude", sa.Double(), nullable=True),
        sa.Column("home_longitude", sa.Double(), nullable=True),
    ):
        op.add_column("customers", column)
    for name, condition in _HOME_CHECKS.items():
        op.create_check_constraint(op.f(f"ck_customers_{name}"), "customers", condition)

    # A demonstration has several restaurants now, so the way over one restaurant no
    # longer finds all its orders.
    op.create_index(
        "ix_orders_demo_session_id_created_at_id",
        "orders",
        ["demo_session_id", "created_at", "id"],
        postgresql_where=sa.text("demo_session_id IS NOT NULL"),
    )

    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("reason", _choice(_REASONS, "reason"), nullable=False),
        sa.Column(
            "failure_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("last_error", sa.String(200), nullable=True),
        sa.Column("provider_reference", sa.String(100), nullable=True),
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount BETWEEN 0 AND 99999999.99", name=op.f("ck_refunds_amount_range")
        ),
        sa.CheckConstraint(
            "failure_count >= 0", name=op.f("ck_refunds_failure_count_not_negative")
        ),
        sa.CheckConstraint(
            "num_nonnulls(claim_token, refunded_at, failed_at) <= 1",
            name=op.f("ck_refunds_one_state"),
        ),
        sa.CheckConstraint(
            "(refunded_at IS NULL) = (provider_reference IS NULL)",
            name=op.f("ck_refunds_success_has_reference"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_refunds_order_id_orders"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refunds")),
        # One order can only ever have one refund.
        sa.UniqueConstraint("order_id", name=op.f("uq_refunds_order_id")),
    )
    op.create_index(
        "ix_refunds_available_at_unfinished",
        "refunds",
        ["available_at"],
        postgresql_where=sa.text("refunded_at IS NULL AND failed_at IS NULL"),
    )
    op.create_index(
        "ix_refunds_failed_at",
        "refunds",
        ["failed_at"],
        postgresql_where=sa.text("failed_at IS NOT NULL"),
    )

    op.create_table(
        "refund_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("refund_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", _choice(_EVENTS, "event_type"), nullable=False),
        sa.Column("detail", sa.String(200), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["refund_id"],
            ["refunds.id"],
            name=op.f("fk_refund_events_refund_id_refunds"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refund_events")),
    )
    op.create_index(
        "ix_refund_events_refund_id_occurred_at",
        "refund_events",
        ["refund_id", "occurred_at"],
    )
    op.create_index(
        "uq_refund_events_refund_id_succeeded",
        "refund_events",
        ["refund_id"],
        unique=True,
        postgresql_where=sa.text("event_type = 'SUCCEEDED'"),
    )


# Reverses this schema change.
def downgrade() -> None:
    """Forget all refunds, deadlines, reasons and homes. THIS CANNOT BE RESTORED.

    Cancelled orders stay CANCELLED. Their payment state goes back to SUCCEEDED, because
    the older version knows no other state for a paid order. So afterwards nobody can see
    any more who got the money back. Save a backup before.
    """
    op.drop_table("refund_events")
    op.drop_table("refunds")
    op.drop_index("ix_orders_demo_session_id_created_at_id", table_name="orders")
    for name in reversed(_HOME_CHECKS):
        op.drop_constraint(op.f(f"ck_customers_{name}"), "customers", type_="check")
    for column in reversed(_HOME_COLUMNS):
        op.drop_column("customers", column)
    op.drop_index("ix_orders_acceptance_deadline_waiting", table_name="orders")
    for name in reversed(_NEW_ORDER_CHECKS):
        op.drop_constraint(op.f(f"ck_orders_{name}"), "orders", type_="check")
    op.execute(
        "UPDATE orders SET payment_status = 'SUCCEEDED' "
        "WHERE payment_status IN ('REFUND_PENDING', 'REFUNDED', 'REFUND_FAILED')"
    )
    _set_payment_rules(("PENDING", "SUCCEEDED"), "payment_status = 'SUCCEEDED'")
    for column in reversed(_ORDER_COLUMNS):
        op.drop_column("orders", column)
