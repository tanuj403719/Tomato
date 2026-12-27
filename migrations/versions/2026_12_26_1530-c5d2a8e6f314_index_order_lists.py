"""index order lists

Revision ID: c5d2a8e6f314
Revises: b41c7f0e9d52
Create Date: 2026-12-26 15:30:00.000000+00:00
"""

from collections.abc import Sequence

from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "c5d2a8e6f314"
down_revision: str | Sequence[str] | None = "b41c7f0e9d52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Applies this schema change.
def upgrade() -> None:
    """Add indexes for listing the orders of a customer and of a restaurant.

    Measured with 200,000 orders: without its index, one page for a restaurant read
    the whole table (6,542 blocks, 28 ms). With it, 24 blocks and 0.03 ms. A page for
    a customer with 733 orders went from 671 blocks to 24.

    No data is changed. While an index is built, new orders have to wait, which takes
    well under a second for tables of this size. For a much larger table, build both
    by hand beforehand with ``CREATE INDEX CONCURRENTLY`` and the same names.
    """
    for owner in ("customer_id", "restaurant_id"):
        op.create_index(
            op.f(f"ix_orders_{owner}_created_at_id"),
            "orders",
            [owner, "created_at", "id"],
            # It may have been built by hand already.
            if_not_exists=True,
        )


# Reverses this schema change.
def downgrade() -> None:
    """Remove both indexes. No data is changed."""
    for owner in ("restaurant_id", "customer_id"):
        op.drop_index(op.f(f"ix_orders_{owner}_created_at_id"), table_name="orders")
