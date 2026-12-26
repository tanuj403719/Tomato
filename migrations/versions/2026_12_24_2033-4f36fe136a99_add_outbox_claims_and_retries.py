"""add outbox claims and retries

Revision ID: 4f36fe136a99
Revises: f38d714d3477
Create Date: 2026-12-24 20:33:00.749107+00:00

Lets several publishers share the outbox: each event can be claimed for a limited
time, tried again later, or set aside when it is invalid.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "4f36fe136a99"
down_revision: str | Sequence[str] | None = "f38d714d3477"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Applies this schema change.
def upgrade() -> None:
    """Add the columns, and replace the index of unpublished events.

    Existing events are kept. Those that are unpublished can be claimed at once,
    in the order in which they were created.
    """
    op.add_column(
        "outbox_events",
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column("outbox_events", sa.Column("claim_token", sa.Uuid()))
    op.add_column("outbox_events", sa.Column("last_error", sa.String(200)))
    op.add_column(
        "outbox_events", sa.Column("rejected_at", sa.DateTime(timezone=True))
    )
    # The default is the time of this migration, which would lose the order.
    op.execute("UPDATE outbox_events SET available_at = created_at")
    op.create_check_constraint(
        op.f("ck_outbox_events_single_state"),
        "outbox_events",
        "num_nonnulls(claim_token, published_at, rejected_at) <= 1",
    )

    op.drop_index("ix_outbox_events_created_at_unpublished", "outbox_events")
    op.create_index(
        "ix_outbox_events_available_at_pending",
        "outbox_events",
        ["available_at"],
        postgresql_where=sa.text("published_at IS NULL AND rejected_at IS NULL"),
    )


# Reverses this schema change.
def downgrade() -> None:
    """Return to the earlier table. Stop every publisher first.

    No event is deleted, but claims, retry times and errors are lost. Rejected
    events become ordinary unpublished events again.
    """
    op.drop_index("ix_outbox_events_available_at_pending", "outbox_events")
    op.create_index(
        "ix_outbox_events_created_at_unpublished",
        "outbox_events",
        ["created_at"],
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_constraint(
        op.f("ck_outbox_events_single_state"), "outbox_events", type_="check"
    )
    op.drop_column("outbox_events", "rejected_at")
    op.drop_column("outbox_events", "last_error")
    op.drop_column("outbox_events", "claim_token")
    op.drop_column("outbox_events", "available_at")
