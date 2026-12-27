"""Restaurant model."""

from sqlalchemy import CheckConstraint, Double, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import DemoScopeMixin, TimestampMixin, UuidPrimaryKeyMixin


# Represents a restaurant where orders are picked up.
class Restaurant(UuidPrimaryKeyMixin, DemoScopeMixin, TimestampMixin, Base):
    """A restaurant and its fixed location.

    There is deliberately no ``orders`` collection: it would grow without
    limit. Query ``Order`` by ``restaurant_id`` with pagination instead.
    """

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("latitude BETWEEN -90 AND 90", name="latitude_range"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="longitude_range"),
    )

    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float] = mapped_column(Double)
    longitude: Mapped[float] = mapped_column(Double)
