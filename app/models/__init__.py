"""SQLAlchemy models that define database tables.

Importing this package registers every table in ``Base.metadata``. Alembic
relies on that, so each new model must be imported here.
"""

from app.models.customer import Customer
from app.models.dispatch_job import DispatchJob
from app.models.order import Order
from app.models.order_status_history import OrderStatusHistory
from app.models.outbox_event import OutboxEvent
from app.models.payment_event import PaymentEvent
from app.models.rejected_message import RejectedMessage
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer

__all__ = [
    "Customer",
    "DispatchJob",
    "Order",
    "OrderStatusHistory",
    "OutboxEvent",
    "PaymentEvent",
    "RejectedMessage",
    "Restaurant",
    "Rider",
    "RiderOffer",
]
