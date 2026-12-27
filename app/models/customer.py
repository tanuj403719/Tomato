"""Customer model."""

from sqlalchemy import CheckConstraint, Double, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import DemoScopeMixin, TimestampMixin, UuidPrimaryKeyMixin


# Represents a person who places orders.
class Customer(UuidPrimaryKeyMixin, DemoScopeMixin, TimestampMixin, Base):
    """A customer's identity.

    Contact and login details are left out until a feature needs them. As with
    restaurants, there is no ``orders`` collection because it could grow
    without limit.
    """

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("home_latitude BETWEEN -90 AND 90", name="home_latitude_range"),
        CheckConstraint(
            "home_longitude BETWEEN -180 AND 180", name="home_longitude_range"
        ),
        # Half an address is of no use to anybody.
        CheckConstraint(
            "num_nonnulls(home_address, home_latitude, home_longitude) IN (0, 3)",
            name="home_complete",
        ),
    )

    name: Mapped[str] = mapped_column(String(200))
    # Where this customer usually wants the food. It is only a suggestion for the order
    # form: every order has a delivery address of its own. Empty for customers of
    # evaluators.
    home_address: Mapped[str | None] = mapped_column(String(500))
    home_latitude: Mapped[float | None] = mapped_column(Double)
    home_longitude: Mapped[float | None] = mapped_column(Double)
