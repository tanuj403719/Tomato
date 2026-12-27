"""isolate demo sessions

Revision ID: d7e4b91c3a58
Revises: c5d2a8e6f314
Create Date: 2026-12-26 23:30:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Identifiers used by Alembic to order migrations.
revision: str = "d7e4b91c3a58"
down_revision: str | Sequence[str] | None = "c5d2a8e6f314"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table whose rows can belong to a demonstration.
_SCOPED_TABLES = ("customers", "restaurants", "riders", "orders")


# Applies this schema change.
def upgrade() -> None:
    """Add the demo sessions, and a column that says what belongs to them.

    Existing rows get NULL, which means ordinary. Some of them may come from earlier
    demonstrations, but nothing in PostgreSQL says from which one, so nobody guesses.
    They keep working like all other ordinary rows, and they can never take part in a
    new demonstration, because NULL matches no session.

    An empty column without a default changes no row, so this is fast even for large
    tables. Code from before this migration can keep running: it ignores the column.
    """
    op.create_table(
        "demo_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_demo_sessions")),
    )
    for table in _SCOPED_TABLES:
        op.add_column(table, sa.Column("demo_session_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_demo_session_id_demo_sessions"),
            table,
            "demo_sessions",
            ["demo_session_id"],
            ["id"],
            ondelete="RESTRICT",
        )


# Reverses this schema change.
def downgrade() -> None:
    """Forget which rows belong to which demonstration. THIS CANNOT BE RESTORED.

    Actors and orders themselves are kept, but afterwards demonstrations are mixed with
    ordinary traffic. End all demo sessions before.
    """
    for table in reversed(_SCOPED_TABLES):
        op.drop_constraint(
            op.f(f"fk_{table}_demo_session_id_demo_sessions"),
            table,
            type_="foreignkey",
        )
        op.drop_column(table, "demo_session_id")
    op.drop_table("demo_sessions")
