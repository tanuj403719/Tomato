"""Columns shared by several models."""

import uuid
from datetime import datetime
from typing import ClassVar

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column


# Adds a UUID primary key to a model.
class UuidPrimaryKeyMixin:
    """Provides the ``id`` column.

    The application generates the value, so an ID is available for related
    rows and event payloads before anything is sent to the database.
    """

    # sort_order places the column first in the table.
    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, sort_order=-1
    )


# Says to which demonstration a row belongs.
class DemoScopeMixin:
    """Provides the ``demo_session_id`` column.

    NULL means ordinary: everything created through the ordinary API, and everything
    from the time before this column existed. Rows with different values must never have
    anything to do with each other.

    The value is set when the row is created and never changes. It always comes from
    the server, never from a request.
    """

    demo_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("demo_sessions.id", ondelete="RESTRICT"), sort_order=1
    )


# Adds creation and modification times to a model.
class TimestampMixin:
    """Provides the ``created_at`` and ``updated_at`` columns.

    The database clock sets both values, so application servers with slightly
    different clocks cannot disagree.
    """

    # Return updated_at as part of each UPDATE. Otherwise, reading it later
    # would need a hidden query, which fails in async code.
    __mapper_args__: ClassVar[dict[str, bool]] = {"eager_defaults": True}

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # onupdate is applied by SQLAlchemy, not PostgreSQL: updates written as raw
    # SQL must set updated_at themselves.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
