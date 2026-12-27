"""Functions that build valid model instances for tests.

Each returns an unsaved object with sensible values. Keyword arguments replace
individual values, so a test shows only what matters to it.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.models import Customer, Order, Restaurant, Rider, RiderOffer
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus


# Builds a customer.
def make_customer(**overrides: Any) -> Customer:
    """Return a valid, unsaved customer.

    Args:
        **overrides: Values that replace the defaults.
    """
    return Customer(**({"name": "Test Customer"} | overrides))


# Builds a restaurant.
def make_restaurant(**overrides: Any) -> Restaurant:
    """Return a valid, unsaved restaurant.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "name": "Test Kitchen",
        "address": "1 Test Street",
        "latitude": 28.61,
        "longitude": 77.21,
    }
    return Restaurant(**(values | overrides))


# Builds a rider.
def make_rider(**overrides: Any) -> Rider:
    """Return a valid, unsaved rider.

    Args:
        **overrides: Values that replace the defaults.
    """
    return Rider(**({"name": "Test Rider"} | overrides))


# Builds an order, with a customer and a restaurant unless they are given.
def make_order(**overrides: Any) -> Order:
    """Return a valid, unsaved and unpaid order for 500.00.

    Args:
        **overrides: Values that replace the defaults.
    """
    values: dict[str, Any] = {
        "delivery_address": "2 Test Street",
        "delivery_latitude": 28.62,
        "delivery_longitude": 77.22,
        "total_amount": Decimal("500.00"),
        "idempotency_key": str(uuid.uuid4()),
        "request_fingerprint": "a" * 64,
    }
    if not {"customer", "customer_id"} & overrides.keys():
        values["customer"] = make_customer()
    if "restaurant_id" not in overrides:
        values["restaurant"] = make_restaurant()
    return Order(**(values | overrides))


# Builds a paid order that is waiting for a rider.
def make_ready_order(**overrides: Any) -> Order:
    """Return a valid, unsaved order that is paid and READY.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "current_status": OrderStatus.READY,
        "payment_status": PaymentStatus.SUCCEEDED,
        "paid_at": datetime.now(UTC),
    }
    return make_order(**(values | overrides))


# Describes an order that was paid and then cancelled.
def cancelled_and_refunded() -> dict[str, Any]:
    """Return the values of a cancelled order whose customer has the money back.

    The database refuses a cancelled order that keeps the money.
    """
    return {
        "current_status": OrderStatus.CANCELLED,
        "payment_status": PaymentStatus.REFUNDED,
        "refunded_at": datetime.now(UTC) + timedelta(seconds=1),
    }


# Builds a paid order that already has a rider.
def make_assigned_order(**overrides: Any) -> Order:
    """Return a valid, unsaved order that is READY and assigned.

    Args:
        **overrides: Values that replace the defaults. Without ``rider``, a
            new one is created.
    """
    values: dict[str, Any] = {"dispatch_status": DispatchStatus.ASSIGNED}
    if "rider" not in overrides:
        values["rider"] = make_rider()
    return make_ready_order(**(values | overrides))


# Builds an offer, with an order and a rider unless they are given.
def make_offer(**overrides: Any) -> RiderOffer:
    """Return a valid, unsaved offer that expires in 30 seconds.

    Args:
        **overrides: Values that replace the defaults.
    """
    values: dict[str, Any] = {
        "expires_at": datetime.now(UTC) + timedelta(seconds=30),
    }
    if "order" not in overrides:
        values["order"] = make_order()
    if "rider" not in overrides:
        values["rider"] = make_rider()
    return RiderOffer(**(values | overrides))
