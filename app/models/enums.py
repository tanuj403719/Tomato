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
    - CANCELLED: the restaurant rejected the paid order, or did not accept it in time.
      This is only possible from PLACED. Once accepted, an order cannot be cancelled.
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
    - FAILED: the search ended without a rider, because the demonstration to which
      the order belongs is over. Otherwise, finding nobody is only temporary, and the
      search continues.
    - COMPLETED: the order was delivered.
    - CANCELLED: the order was cancelled before the search began. Nobody ever looks for
      a rider for it.
    """

    NOT_STARTED = "NOT_STARTED"
    SEARCHING = "SEARCHING"
    OFFER_PENDING = "OFFER_PENDING"
    ASSIGNED = "ASSIGNED"
    FAILED = "FAILED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


# Lists where the money of an order is.
class PaymentStatus(StrEnum):
    """Payment state of an order.

    PENDING -> SUCCEEDED, and only if the order is cancelled afterwards:
    SUCCEEDED -> REFUND_PENDING -> REFUNDED, or REFUND_FAILED.

    - PENDING: nobody has paid yet.
    - SUCCEEDED: the customer has paid, and we keep the money for the food.
    - REFUND_PENDING: the order was cancelled. The money has to go back, and a worker
      takes care of it. Nothing has been given back yet.
    - REFUNDED: the payment system confirmed that the customer has the money again.
    - REFUND_FAILED: all automatic attempts have failed. The customer still has to get
      the money, and a person must look at it. See ``app/commands/retry_refunds.py``.
    """

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    REFUND_PENDING = "REFUND_PENDING"
    REFUNDED = "REFUNDED"
    REFUND_FAILED = "REFUND_FAILED"


# Lists why an order was cancelled.
class CancellationReason(StrEnum):
    """Who or what stopped a paid order.

    - RESTAURANT_REJECTED: the restaurant said that it cannot prepare the order.
    - RESTAURANT_ACCEPTANCE_TIMEOUT: the restaurant did not answer until the deadline.
    """

    RESTAURANT_REJECTED = "RESTAURANT_REJECTED"
    RESTAURANT_ACCEPTANCE_TIMEOUT = "RESTAURANT_ACCEPTANCE_TIMEOUT"


# Lists what a restaurant can say when it rejects an order.
class RejectionReason(StrEnum):
    """Why a restaurant cannot prepare an order.

    The list is fixed on purpose. The customer reads the reason, so a free text could
    contain insults or private data, and nobody could count the reasons.
    """

    ITEM_UNAVAILABLE = "ITEM_UNAVAILABLE"
    KITCHEN_TOO_BUSY = "KITCHEN_TOO_BUSY"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    TECHNICAL_PROBLEM = "TECHNICAL_PROBLEM"


# Lists what can happen to a refund.
class RefundEventType(StrEnum):
    """One step in the history of a refund.

    - REQUESTED: the order was cancelled, and the refund was written down with it.
    - ATTEMPT_FAILED: the payment system did not confirm it. It is tried again.
    - SUCCEEDED: the customer has the money again. Possible only once per refund.
    - GAVE_UP: the last automatic attempt has failed.
    - RETRY_REQUESTED: a person started the attempts again after GAVE_UP.
    """

    REQUESTED = "REQUESTED"
    ATTEMPT_FAILED = "ATTEMPT_FAILED"
    SUCCEEDED = "SUCCEEDED"
    GAVE_UP = "GAVE_UP"
    RETRY_REQUESTED = "RETRY_REQUESTED"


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
