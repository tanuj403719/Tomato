"""Base class shared by all database models."""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Predictable names for indexes and constraints. Without them, some constraints
# have no name in our models and Alembic cannot reliably change them later.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


# Parent of every future SQLAlchemy model.
class Base(DeclarativeBase):
    """Declarative base that collects the definitions of all tables.

    Every model inherits from this class, which registers its table in
    ``Base.metadata``. Alembic will read that metadata to create migrations.
    """

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
