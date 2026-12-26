"""Order status history model."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import OrderStatus, status_type
from app.models.mixins import UuidPrimaryKeyMixin

# Imported for type checkers only; importing at runtime would be circular.
if TYPE_CHECKING:
    from app.models.order import Order


# Represents one change of an order's status.
class OrderStatusHistory(UuidPrimaryKeyMixin, Base):
    """A permanent record of one status change.

    Rows are only ever added. They must not be updated or deleted.
    """

    __tablename__ = "order_status_history"
    __table_args__ = (
        # IS DISTINCT FROM also gives a correct answer for the first entry,
        # where previous_status is NULL.
        CheckConstraint(
            "previous_status IS DISTINCT FROM new_status", name="status_changed"
        ),
        # One order's history in chronological order.
        Index("ix_order_status_history_order_id_changed_at", "order_id", "changed_at"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT")
    )
    # Empty for the first entry, because a new order had no earlier status.
    previous_status: Mapped[OrderStatus | None] = mapped_column(
        status_type(OrderStatus, "previous_status")
    )
    new_status: Mapped[OrderStatus] = mapped_column(
        status_type(OrderStatus, "new_status")
    )
    # now() returns the start time of the transaction, so two changes in one
    # transaction would look simultaneous. clock_timestamp() is the real time.
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )

    order: Mapped["Order"] = relationship(back_populates="status_history", lazy="raise")
