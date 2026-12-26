"""forbid rider before assignment

Revision ID: f38d714d3477
Revises: 200f115666b8
Create Date: 2026-12-24 10:19:17.116882+00:00

Written by hand: Alembic does not detect changes to CHECK constraints.
"""

from collections.abc import Sequence

from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "f38d714d3477"
down_revision: str | Sequence[str] | None = "200f115666b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Applies this schema change.
def upgrade() -> None:
    """Require an empty rider until dispatch has assigned one.

    PostgreSQL checks the existing orders too. If one breaks the rule, the
    migration fails and changes nothing: a person has to decide whether its
    rider or its dispatch status is wrong.
    """
    op.create_check_constraint(
        op.f("ck_orders_rider_absent_until_assigned"),
        "orders",
        "dispatch_status NOT IN "
        "('NOT_STARTED', 'SEARCHING', 'OFFER_PENDING', 'FAILED') "
        "OR rider_id IS NULL",
    )


# Reverses this schema change.
def downgrade() -> None:
    """Remove the rule. No data is changed."""
    op.drop_constraint(
        op.f("ck_orders_rider_absent_until_assigned"), "orders", type_="check"
    )
