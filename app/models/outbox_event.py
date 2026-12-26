"""Outbox event model."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import UuidPrimaryKeyMixin

# Imported for type checkers only; it is not needed at runtime.
if TYPE_CHECKING:
    from app.models.order import Order


# Type of the event that starts the search for a rider.
ORDER_READY_FOR_DISPATCH = "ORDER_READY_FOR_DISPATCH"


# Represents a message waiting to be sent to the queue.
class OutboxEvent(UuidPrimaryKeyMixin, Base):
    """An event saved in the same transaction as the change it describes.

    The order service adds an ``ORDER_READY_FOR_DISPATCH`` event in the
    transaction that changes an order to READY. No other change adds one.

    The publisher in ``app/workers/outbox_publisher.py`` sends the events to
    Redis. ``app/repositories/outbox.py`` explains the states of an event. The
    dispatch worker uses ``id`` to recognise an event it already handled.
    """

    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="attempt_count_not_negative"),
        # A finished event has no owner, and is not both published and rejected.
        CheckConstraint(
            "num_nonnulls(claim_token, published_at, rejected_at) <= 1",
            name="single_state",
        ),
        # Contains only events still to be sent, so it stays small.
        Index(
            "ix_outbox_events_available_at_pending",
            "available_at",
            postgresql_where=text("published_at IS NULL AND rejected_at IS NULL"),
        ),
        # For the repair of lost messages, which looks for the event of an order.
        Index("ix_outbox_events_order_id", "order_id"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT")
    )
    event_type: Mapped[str] = mapped_column(String(100))
    # none_as_null stores Python's None as SQL NULL, which this column rejects,
    # instead of the JSON value null, which it would accept.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # When Redis had confirmed the message. Never set before that.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Attempts to send that ended with a result, whether success or failure.
    attempt_count: Mapped[int] = mapped_column(server_default=text("0"))
    # Nobody may claim the event before this time. It is the end of the current
    # claim, or the time of the next attempt after a failure.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Changes with every claim, so an earlier owner can be recognised.
    claim_token: Mapped[uuid.UUID | None]
    # Short reason for the latest failure or rejection.
    last_error: Mapped[str | None] = mapped_column(String(200))
    # Set for invalid events, which are kept for a person to look at.
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    order: Mapped["Order"] = relationship(lazy="raise")
