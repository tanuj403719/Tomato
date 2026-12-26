"""index outbox events by order

Revision ID: b41c7f0e9d52
Revises: 7456476fa93e
Create Date: 2026-12-25 23:45:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "b41c7f0e9d52"
down_revision: str | Sequence[str] | None = "7456476fa93e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Applies this schema change.
def upgrade() -> None:
    """Add an index for finding the event of an order.

    The repair of lost messages asks for it. Without the index, PostgreSQL reads the
    whole table each time, which grows with every order. No data is changed. While
    the index is built, new events have to wait; that takes well under a second for
    50,000 events. For a much larger table, build it by hand beforehand with
    ``CREATE INDEX CONCURRENTLY`` and the same name.
    """
    op.create_index(
        op.f("ix_outbox_events_order_id"),
        "outbox_events",
        ["order_id"],
        # It may have been built by hand already.
        if_not_exists=True,
    )


# Reverses this schema change.
def downgrade() -> None:
    """Remove the index. No data is changed."""
    op.drop_index(op.f("ix_outbox_events_order_id"), table_name="outbox_events")
