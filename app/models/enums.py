"""Status values stored in the database."""

from enum import StrEnum

from sqlalchemy import Enum


# Lists whether a rider is working.
class RiderAvailability(StrEnum):
    """Working state of a rider, independent of their location.

    This does not say who is online: only a recent location in Redis does. The
    rider search leaves out BUSY riders, as a deliberate pause, and treats the
    other two alike. Nothing changes this value yet, so riders keep OFFLINE.
    """

    OFFLINE = "OFFLINE"
    AVAILABLE = "AVAILABLE"
    BUSY = "BUSY"


# Lists the stages of an order.
class OrderStatus(StrEnum):
    """Stage of an order, from creation to delivery.

    Normal lifecycle, enforced by ``app/services/order_status.py``:
    PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED.

    - PLACED: the customer created the order.
    - ACCEPTED: the restaurant accepted it; payment must have succeeded.
    - READY: the food is prepared; the rider search can begin.
    - PICKED_UP: the assigned rider collected the food.
    - DELIVERED: the customer received the food.
    - CANCELLED: the order was stopped. Who may cancel, and until which stage,
      is not decided yet.
    """

    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


# Lists the stages of finding a rider for an order.
class DispatchStatus(StrEnum):
    """Progress of rider dispatch, which begins once an order is READY.

    - NOT_STARTED: the dispatch worker has not received the order yet.
    - SEARCHING: a dispatch job exists. It is looking for riders, or waiting to
      look again.
    - OFFER_PENDING: at least one rider was asked and can still accept.
    - ASSIGNED: a rider accepted. The food is still READY, or PICKED_UP.
    - FAILED: not used. Finding nobody is temporary, so the search continues.
    - COMPLETED: the order was delivered.
    - CANCELLED: not used yet.
    """

    NOT_STARTED = "NOT_STARTED"
    SEARCHING = "SEARCHING"
    OFFER_PENDING = "OFFER_PENDING"
    ASSIGNED = "ASSIGNED"
    FAILED = "FAILED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


# Lists whether an order has been paid for.
class PaymentStatus(StrEnum):
    """Payment state of an order, independent of its preparation."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"


# Lists the possible outcomes of offering an order to a rider.
class OfferStatus(StrEnum):
    """State of one offer made to one rider."""

    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


# Builds the column type used for every status column.
def status_type(status_class: type[StrEnum], constraint_name: str) -> Enum:
    """Create a text column type restricted to the values of an enum.

    Args:
        status_class: Enum whose members are the allowed values.
        constraint_name: Short name of the CHECK constraint. The naming
            convention adds the ``ck_<table>_`` prefix.

    Returns:
        A VARCHAR type with a CHECK constraint. A native PostgreSQL ENUM is
        avoided because its values are difficult to remove later.
    """
    return Enum(
        status_class,
        name=constraint_name,
        native_enum=False,
        create_constraint=True,
        # Leaves room for longer values without altering the column.
        length=32,
    )
