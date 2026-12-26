"""Payment event model."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import UuidPrimaryKeyMixin

# Imported for type checkers only; it is not needed at runtime.
if TYPE_CHECKING:
    from app.models.order import Order


# Represents one accepted webhook event about a payment.
class PaymentEvent(UuidPrimaryKeyMixin, Base):
    """A permanent record of a payment event that was applied or acknowledged.

    It contains no signatures, card details or raw payload. Rejected events
    are not stored.
    """

    __tablename__ = "payment_events"
    __table_args__ = (
        # The guarantee behind webhook idempotency: even simultaneous
        # deliveries of one event can create only one row.
        UniqueConstraint("external_event_id"),
        CheckConstraint("amount BETWEEN 0 AND 99999999.99", name="amount_range"),
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'", name="request_fingerprint_sha256"
        ),
        # Payment events of one order.
        Index("ix_payment_events_order_id", "order_id"),
    )

    # ID chosen by the payment sender. Our own id column stays independent of it.
    external_event_id: Mapped[str] = mapped_column(String(255))
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT")
    )
    event_type: Mapped[str] = mapped_column(String(100))
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    # SHA-256 of the meaningful content, to detect an ID reused for other data.
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    # now() is when the transaction began and clock_timestamp() the actual time,
    # so the difference shows how long an event waited for the order's lock.
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )

    order: Mapped["Order"] = relationship(lazy="raise")
