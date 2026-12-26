"""Dispatch job model."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UuidPrimaryKeyMixin


# Represents the ongoing search for a rider for one order.
class DispatchJob(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """Work that must continue until an order has a rider.

    The row survives crashes and restarts of every worker. It is also the proof
    that an event was handled: one order can only ever have one job.

    ``orders.dispatch_status`` says how far the search is. This row says when
    somebody has to look at the order again.
    """

    __tablename__ = "dispatch_jobs"
    __table_args__ = (
        CheckConstraint(
            "offer_round >= 0 AND failure_count >= 0", name="counts_not_negative"
        ),
        CheckConstraint(
            "num_nonnulls(claim_token, finished_at) <= 1",
            name="finished_without_owner",
        ),
        # Contains only unfinished jobs, so it stays small.
        Index(
            "ix_dispatch_jobs_available_at_unfinished",
            "available_at",
            postgresql_where=text("finished_at IS NULL"),
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT"), unique=True
    )
    # Outbox event that started the search.
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("outbox_events.id", ondelete="RESTRICT"), unique=True
    )
    # How many times riders have been offered the order.
    offer_round: Mapped[int] = mapped_column(server_default=text("0"))
    # Technical failures in a row. Finding no rider is not a failure.
    failure_count: Mapped[int] = mapped_column(server_default=text("0"))
    # When the job is due: at once, when its offers expire, at the next attempt,
    # or, while it is claimed, when the claim ends.
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Changes with every claim, so an earlier owner can be recognised.
    claim_token: Mapped[uuid.UUID | None]
    last_error: Mapped[str | None] = mapped_column(String(200))
    # Set when nobody needs to look for a rider any more.
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
