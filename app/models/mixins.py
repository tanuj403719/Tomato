"""Columns shared by several models."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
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


# Adds creation and modification times to a model.
class TimestampMixin:
    """Provides the ``created_at`` and ``updated_at`` columns.

    The database clock sets both values, so application servers with slightly
    different clocks cannot disagree.
    """

    # Return updated_at as part of each UPDATE. Otherwise, reading it later
    # would need a hidden query, which fails in async code.
    __mapper_args__ = {"eager_defaults": True}

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # onupdate is applied by SQLAlchemy, not PostgreSQL: updates written as raw
    # SQL must set updated_at themselves.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
