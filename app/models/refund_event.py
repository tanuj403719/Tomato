"""Refund event model."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import RefundEventType, status_type
from app.models.mixins import UuidPrimaryKeyMixin


# Represents one step of a refund.
class RefundEvent(UuidPrimaryKeyMixin, Base):
    """A permanent record of what happened to a refund, and when.

    ``refunds`` only knows the present. This table keeps the past, such as attempts that
    failed before one succeeded. Rows are added and never changed.
    """

    __tablename__ = "refund_events"
    __table_args__ = (
        # The history of one refund, in order.
        Index("ix_refund_events_refund_id_occurred_at", "refund_id", "occurred_at"),
        # The last line of defence against paying twice: PostgreSQL refuses a second
        # success for the same refund.
        Index(
            "uq_refund_events_refund_id_succeeded",
            "refund_id",
            unique=True,
            postgresql_where=text("event_type = 'SUCCEEDED'"),
        ),
    )

    refund_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("refunds.id", ondelete="RESTRICT")
    )
    event_type: Mapped[RefundEventType] = mapped_column(
        status_type(RefundEventType, "event_type")
    )
    # Short reason without private data, for example the type of an error.
    detail: Mapped[str | None] = mapped_column(String(200))
    # The actual time. now() would be the start of the transaction, and two events of
    # one transaction would have the same time.
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
