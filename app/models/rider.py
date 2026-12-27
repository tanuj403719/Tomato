"""Rider model."""

from sqlalchemy import CheckConstraint, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import RiderAvailability, status_type
from app.models.mixins import DemoScopeMixin, TimestampMixin, UuidPrimaryKeyMixin


# Represents a person who delivers orders.
class Rider(UuidPrimaryKeyMixin, DemoScopeMixin, TimestampMixin, Base):
    """A rider's identity, availability and capacity.

    Live location and online presence are not stored here. They change every few
    seconds and are kept in Redis. The number of active orders is not stored
    either: it is counted from the orders table, so the two can never disagree.
    """

    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity BETWEEN 1 AND 3", name="capacity_range"),
    )

    name: Mapped[str] = mapped_column(String(200))
    # Not the online status, which only Redis knows. See RiderAvailability.
    availability_status: Mapped[RiderAvailability] = mapped_column(
        status_type(RiderAvailability, "availability_status"),
        server_default=RiderAvailability.OFFLINE.value,
    )
    # Most active orders this rider may carry at once. PostgreSQL limits the
    # value; the acceptance service checks the count under a row lock.
    capacity: Mapped[int] = mapped_column(server_default=text("3"))
