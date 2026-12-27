"""Order model."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OrderStatus,
    PaymentStatus,
    RejectionReason,
    status_type,
)
from app.models.mixins import DemoScopeMixin, TimestampMixin, UuidPrimaryKeyMixin

# Imported for type checkers only; importing at runtime would be circular.
if TYPE_CHECKING:
    from app.models.customer import Customer
    from app.models.order_status_history import OrderStatusHistory
    from app.models.restaurant import Restaurant
    from app.models.rider import Rider
    from app.models.rider_offer import RiderOffer


# Represents a customer's order and its delivery.
class Order(UuidPrimaryKeyMixin, DemoScopeMixin, TimestampMixin, Base):
    """An order, its destination, its assigned rider and its three statuses.

    ``current_status`` follows the food, ``dispatch_status`` the search for a
    rider, and ``payment_status`` the money.
    """

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "delivery_latitude BETWEEN -90 AND 90", name="delivery_latitude_range"
        ),
        CheckConstraint(
            "delivery_longitude BETWEEN -180 AND 180", name="delivery_longitude_range"
        ),
        # A SHA-256 hash written as text is always 64 hexadecimal characters.
        CheckConstraint(
            "request_fingerprint ~ '^[0-9a-f]{64}$'", name="request_fingerprint_sha256"
        ),
        # The upper limit also rejects NaN, which PostgreSQL treats as larger
        # than every number, so ">= 0" alone would accept it.
        CheckConstraint(
            "total_amount BETWEEN 0 AND 99999999.99", name="total_amount_range"
        ),
        CheckConstraint(
            "(payment_status <> 'PENDING') = (paid_at IS NOT NULL)",
            name="paid_at_matches_payment_status",
        ),
        # A restaurant can only accept an order that has been paid for. An
        # unpaid order can still be cancelled.
        CheckConstraint(
            "current_status IN ('PLACED', 'CANCELLED') OR payment_status = 'SUCCEEDED'",
            name="paid_before_acceptance",
        ),
        # Cancelling and giving the money back belong together. A paid order that is
        # cancelled can never keep the money, and an order that goes on can never lose
        # it. PostgreSQL refuses to save anything else, whatever the code does.
        CheckConstraint(
            "payment_status = 'PENDING' "
            "OR (current_status = 'CANCELLED') = (payment_status <> 'SUCCEEDED')",
            name="cancelled_means_refund",
        ),
        CheckConstraint(
            "(payment_status = 'REFUNDED') = (refunded_at IS NOT NULL)",
            name="refunded_at_matches_payment_status",
        ),
        # The time to accept begins with the payment, so there is none without it.
        CheckConstraint(
            "acceptance_deadline IS NULL "
            "OR (paid_at IS NOT NULL AND acceptance_deadline > paid_at)",
            name="acceptance_deadline_after_payment",
        ),
        CheckConstraint(
            "current_status = 'CANCELLED' "
            "OR num_nonnulls(cancelled_at, cancellation_reason) = 0",
            name="cancellation_details_only_when_cancelled",
        ),
        # A rejection always says why, and nothing else has such a reason.
        CheckConstraint(
            "(rejection_reason IS NOT NULL) "
            "= (cancellation_reason IS NOT DISTINCT FROM 'RESTAURANT_REJECTED')",
            name="rejection_reason_when_rejected",
        ),
        CheckConstraint(
            "dispatch_status NOT IN ('ASSIGNED', 'COMPLETED') OR rider_id IS NOT NULL",
            name="rider_present_when_assigned",
        ),
        # The reverse: until a rider has accepted, none may be recorded. This
        # covers PLACED and ACCEPTED orders, which are always NOT_STARTED.
        # CANCELLED is left out so that a stopped delivery keeps its rider.
        CheckConstraint(
            "dispatch_status NOT IN "
            "('NOT_STARTED', 'SEARCHING', 'OFFER_PENDING', 'FAILED') "
            "OR rider_id IS NULL",
            name="rider_absent_until_assigned",
        ),
        # Dispatch cannot start before READY, and food can only be picked up by
        # an assigned rider. Cancelled orders may keep any dispatch status.
        CheckConstraint(
            "CASE current_status "
            "WHEN 'PLACED' THEN dispatch_status = 'NOT_STARTED' "
            "WHEN 'ACCEPTED' THEN dispatch_status = 'NOT_STARTED' "
            "WHEN 'READY' THEN dispatch_status IN "
            "('NOT_STARTED', 'SEARCHING', 'OFFER_PENDING', 'FAILED', 'ASSIGNED') "
            "WHEN 'PICKED_UP' THEN dispatch_status = 'ASSIGNED' "
            "WHEN 'DELIVERED' THEN dispatch_status = 'COMPLETED' "
            "ELSE TRUE END",
            name="dispatch_matches_current_status",
        ),
        # Keys are unique per customer, so customers cannot affect each other.
        UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_orders_customer_id_idempotency_key",
        ),
        # A rider's active orders, counted on every acceptance. A rider is only
        # ever assigned from READY onwards, so these two statuses are enough.
        Index(
            "ix_orders_rider_id_active",
            "rider_id",
            postgresql_where=text(
                "rider_id IS NOT NULL AND current_status IN ('READY', 'PICKED_UP')"
            ),
        ),
        # A rider's orders by date.
        Index("ix_orders_rider_id_created_at", "rider_id", "created_at"),
        # The order lists of a customer and of a restaurant, page by page. The ID
        # decides between orders of the same moment, so it is part of the index.
        Index("ix_orders_customer_id_created_at_id", "customer_id", "created_at", "id"),
        Index(
            "ix_orders_restaurant_id_created_at_id", "restaurant_id", "created_at", "id"
        ),
        # Orders in a given status by date, such as the longest-waiting ones.
        Index("ix_orders_current_status_created_at", "current_status", "created_at"),
        # The orders of one demonstration, page by page, over all its customers and
        # restaurants. Ordinary orders are not in it, so they cost nothing.
        Index(
            "ix_orders_demo_session_id_created_at_id",
            "demo_session_id",
            "created_at",
            "id",
            postgresql_where=text("demo_session_id IS NOT NULL"),
        ),
        # Paid orders that wait for their restaurant, by deadline. The worker looks for
        # expired ones twice per second. An order leaves this index as soon as it is
        # accepted or cancelled, so the index stays tiny, however many orders exist.
        Index(
            "ix_orders_acceptance_deadline_waiting",
            "acceptance_deadline",
            postgresql_where=text(
                "acceptance_deadline IS NOT NULL AND current_status = 'PLACED'"
            ),
        ),
    )

    restaurant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("restaurants.id", ondelete="RESTRICT")
    )
    # Empty until a rider accepts an offer.
    rider_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("riders.id", ondelete="RESTRICT")
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id", ondelete="RESTRICT")
    )
    delivery_address: Mapped[str] = mapped_column(String(500))
    delivery_latitude: Mapped[float] = mapped_column(Double)
    delivery_longitude: Mapped[float] = mapped_column(Double)
    current_status: Mapped[OrderStatus] = mapped_column(
        status_type(OrderStatus, "current_status"),
        server_default=OrderStatus.PLACED.value,
    )
    dispatch_status: Mapped[DispatchStatus] = mapped_column(
        status_type(DispatchStatus, "dispatch_status"),
        server_default=DispatchStatus.NOT_STARTED.value,
    )
    payment_status: Mapped[PaymentStatus] = mapped_column(
        status_type(PaymentStatus, "payment_status"),
        server_default=PaymentStatus.PENDING.value,
    )
    # Empty until payment succeeds.
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Until when the restaurant must accept. Written once, together with paid_at. Also
    # empty for orders that were paid before this rule existed: they never expire.
    acceptance_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    # Empty unless the order was cancelled.
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[CancellationReason | None] = mapped_column(
        status_type(CancellationReason, "cancellation_reason")
    )
    # What the restaurant said, if it rejected the order.
    rejection_reason: Mapped[RejectionReason | None] = mapped_column(
        status_type(RejectionReason, "rejection_reason")
    )
    # Empty until the payment system has confirmed the refund.
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # NUMERIC is exact, unlike floating point. Same unit as the webhook amount.
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    idempotency_key: Mapped[str] = mapped_column(String(255))
    request_fingerprint: Mapped[str] = mapped_column(String(64))

    # lazy="raise" turns an accidental hidden query into a clear error. Load
    # related rows explicitly, for example with selectinload(Order.offers).
    customer: Mapped["Customer"] = relationship(lazy="raise")
    restaurant: Mapped["Restaurant"] = relationship(lazy="raise")
    rider: Mapped["Rider | None"] = relationship(lazy="raise")
    # passive_deletes="all" leaves deletion rules entirely to PostgreSQL, which
    # refuses to delete an order that has offers or history.
    offers: Mapped[list["RiderOffer"]] = relationship(
        back_populates="order", lazy="raise", passive_deletes="all"
    )
    status_history: Mapped[list["OrderStatusHistory"]] = relationship(
        back_populates="order",
        lazy="raise",
        passive_deletes="all",
        order_by="OrderStatusHistory.changed_at",
    )
