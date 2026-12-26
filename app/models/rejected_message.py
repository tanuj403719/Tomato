"""Rejected message model."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import UuidPrimaryKeyMixin


# Represents a stream message that can never be handled.
class RejectedMessage(UuidPrimaryKeyMixin, Base):
    """A message that a person has to look at.

    The content is not copied, because it may be anything. The entry stays in
    the Redis Stream and can be found there with ``entry_id``.
    """

    __tablename__ = "rejected_messages"
    __table_args__ = (
        # Rejecting the same message twice leaves one row.
        UniqueConstraint(
            "stream", "entry_id", name="uq_rejected_messages_stream_entry_id"
        ),
    )

    stream: Mapped[str] = mapped_column(String(200))
    entry_id: Mapped[str] = mapped_column(String(50))
    # Empty if the message had no readable ID. Not a foreign key, because the ID
    # may be wrong, which can be the very reason for the rejection.
    event_id: Mapped[uuid.UUID | None]
    reason: Mapped[str] = mapped_column(String(200))
    rejected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
