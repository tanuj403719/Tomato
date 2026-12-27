"""Demo session model."""

from datetime import datetime

from sqlalchemy import DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UuidPrimaryKeyMixin


# Represents one isolated demonstration.
class DemoSessionRecord(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """The lasting proof that a demonstration exists, and whether it is over.

    Redis also knows the running sessions, but only to connect a browser's cookie with
    them. Redis may lose its data. This row decides who belongs together and whether
    they may still act, so nothing is mixed up after an outage or a restart.

    Customers, restaurants, riders and orders point to this row. It is never deleted
    while they exist.
    """

    __tablename__ = "demo_sessions"

    # The latest possible end, decided when the session starts.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the visitor ends the session earlier. Never cleared again.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
