"""add dispatch jobs

Revision ID: 7456476fa93e
Revises: 4f36fe136a99
Create Date: 2026-12-24 21:21:27.658854+00:00

Adds the durable list of orders that need a rider, and a record of stream messages
that could not be used. Existing tables are not changed.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "7456476fa93e"
down_revision: str | Sequence[str] | None = "4f36fe136a99"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Builds a column that holds a point in time.
def time_column(name: str, *, has_default: bool) -> sa.Column:
    """Describe a time column.

    Args:
        name: Name of the column.
        has_default: Whether it is required and starts as the current time.
            Otherwise it may be empty.

    Returns:
        A new column.
    """
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if has_default else None,
        nullable=not has_default,
    )


# Applies this schema change.
def upgrade() -> None:
    """Create both tables. They start empty."""
    op.create_table(
        "dispatch_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("offer_round", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failure_count", sa.Integer(), server_default="0", nullable=False),
        time_column("available_at", has_default=True),
        sa.Column("claim_token", sa.Uuid()),
        sa.Column("last_error", sa.String(200)),
        time_column("finished_at", has_default=False),
        time_column("created_at", has_default=True),
        time_column("updated_at", has_default=True),
        sa.CheckConstraint(
            "offer_round >= 0 AND failure_count >= 0",
            name=op.f("ck_dispatch_jobs_counts_not_negative"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(claim_token, finished_at) <= 1",
            name=op.f("ck_dispatch_jobs_finished_without_owner"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_dispatch_jobs_order_id_orders"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["outbox_events.id"],
            name=op.f("fk_dispatch_jobs_event_id_outbox_events"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dispatch_jobs")),
        sa.UniqueConstraint("order_id", name=op.f("uq_dispatch_jobs_order_id")),
        sa.UniqueConstraint("event_id", name=op.f("uq_dispatch_jobs_event_id")),
    )
    op.create_index(
        "ix_dispatch_jobs_available_at_unfinished",
        "dispatch_jobs",
        ["available_at"],
        postgresql_where=sa.text("finished_at IS NULL"),
    )
    op.create_table(
        "rejected_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("stream", sa.String(200), nullable=False),
        sa.Column("entry_id", sa.String(50), nullable=False),
        sa.Column("event_id", sa.Uuid()),
        sa.Column("reason", sa.String(200), nullable=False),
        time_column("rejected_at", has_default=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rejected_messages")),
        sa.UniqueConstraint(
            "stream", "entry_id", name="uq_rejected_messages_stream_entry_id"
        ),
    )


# Reverses this schema change.
def downgrade() -> None:
    """Remove both tables AND THEIR DATA. Stop every dispatch worker first.

    Orders and offers are kept, but nobody continues to look for riders.
    """
    op.drop_table("rejected_messages")
    op.drop_table("dispatch_jobs")
