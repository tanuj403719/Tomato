"""Customer model."""

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UuidPrimaryKeyMixin


# Represents a person who places orders.
class Customer(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A customer's identity.

    Contact and login details are left out until a feature needs them. As with
    restaurants, there is no ``orders`` collection because it could grow
    without limit.
    """

    __tablename__ = "customers"

    name: Mapped[str] = mapped_column(String(200))
