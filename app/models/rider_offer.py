"""Rider offer model."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import OfferStatus, status_type
from app.models.mixins import UuidPrimaryKeyMixin

# Imported for type checkers only; importing at runtime would be circular.
if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.rider import Rider


# Represents one order being offered to one rider.
class RiderOffer(UuidPrimaryKeyMixin, Base):
    """An offer to deliver an order, and the rider's answer."""

    __tablename__ = "rider_offers"
    __table_args__ = (
        CheckConstraint("expires_at > offered_at", name="expires_after_offered"),
        # A response time exists exactly when the rider has answered.
        CheckConstraint(
            "(status IN ('ACCEPTED', 'REJECTED')) = (responded_at IS NOT NULL)",
            name="responded_at_matches_status",
        ),
        # At most one rider can win an order.
        Index(
            "uq_rider_offers_order_id_accepted",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'ACCEPTED'"),
        ),
        # A repeated dispatch job cannot offer an order twice to one rider. A
        # new offer is still possible after the previous one expires.
        Index(
            "uq_rider_offers_order_id_rider_id_pending",
            "order_id",
            "rider_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        # All offers of an order, whatever their status.
        Index("ix_rider_offers_order_id", "order_id"),
        # Offers a rider can still answer.
        Index(
            "ix_rider_offers_rider_id_expires_at_pending",
            "rider_id",
            "expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        # Unanswered offers whose time is up, across all riders.
        Index(
            "ix_rider_offers_expires_at_pending",
            "expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT")
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("riders.id", ondelete="RESTRICT")
    )
    status: Mapped[OfferStatus] = mapped_column(
        status_type(OfferStatus, "status"),
        server_default=OfferStatus.PENDING.value,
    )
    offered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # No default: how long an offer lasts is a business rule for the service.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    order: Mapped["Order"] = relationship(back_populates="offers", lazy="raise")
    rider: Mapped["Rider"] = relationship(lazy="raise")
