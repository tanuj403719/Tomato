"""Refund model."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import CancellationReason, status_type
from app.models.mixins import TimestampMixin, UuidPrimaryKeyMixin


# Represents the duty to give the money of one order back.
class Refund(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """Money that a customer must get back, and how far that is.

    The row is written in the same transaction that cancels the order. So there is never
    a cancelled order whose refund was forgotten, even if the program ends in the next
    moment. A worker finds the row later and does the rest. It works like a
    transactional outbox, but the reader is our own worker, so no message queue is
    needed.

    ``order_id`` is unique: one order can only ever have one refund. ``id`` is also the
    idempotency key for the payment system. Each attempt sends the same key, so the
    system recognises a repetition and does not pay twice.

    ``created_at`` is the moment when the refund was requested.
    """

    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint("amount BETWEEN 0 AND 99999999.99", name="amount_range"),
        CheckConstraint("failure_count >= 0", name="failure_count_not_negative"),
        # A refund is waiting, claimed by a worker, done, or given up. Never two of
        # these at once.
        CheckConstraint(
            "num_nonnulls(claim_token, refunded_at, failed_at) <= 1",
            name="one_state",
        ),
        # Nobody may claim success without the receipt of the payment system.
        CheckConstraint(
            "(refunded_at IS NULL) = (provider_reference IS NULL)",
            name="success_has_reference",
        ),
        # Contains only unfinished refunds, so it stays small.
        Index(
            "ix_refunds_available_at_unfinished",
            "available_at",
            postgresql_where=text("refunded_at IS NULL AND failed_at IS NULL"),
        ),
        # Refunds that need a person. There should be none, so it is usually empty.
        Index(
            "ix_refunds_failed_at",
            "failed_at",
            postgresql_where=text("failed_at IS NOT NULL"),
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"), unique=True
    )
    # Copied from the order, so that it is the original price for ever.
    amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    reason: Mapped[CancellationReason] = mapped_column(
        status_type(CancellationReason, "reason")
    )
    # Failed attempts in a row. A person who starts it again begins at zero.
    failure_count: Mapped[int] = mapped_column(server_default=text("0"))
    # When the refund is due: at once, at the next attempt, or, while it is claimed,
    # when the claim ends.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Changes with every claim, so an earlier owner can be recognised.
    claim_token: Mapped[uuid.UUID | None]
    last_error: Mapped[str | None] = mapped_column(String(200))
    # Receipt of the payment system.
    provider_reference: Mapped[str | None] = mapped_column(String(100))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when all automatic attempts have failed.
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
