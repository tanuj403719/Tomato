"""Prepared orders, written directly into a load test database.

They go through ``COPY``, the fastest way into PostgreSQL. All constraints still
apply, so impossible combinations are refused. Orders that are part of a measured
workload are never created here: they go through the API.
"""

import json
import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntEnum

import asyncpg

# Marks prepared orders, so that reports can leave them out.
SEED_PREFIX = "seed-"
_FINGERPRINT = "0" * 64
_TOTAL = Decimal("500.00")


# Lists how far a prepared order can be.
class Progress(IntEnum):
    """Stage of a prepared order. Each stage includes everything before it."""

    PLACED = 1
    PAID = 2
    ACCEPTED = 3
    OFFERED = 4
    ASSIGNED = 5
    PICKED_UP = 6
    DELIVERED = 7


# Current status and dispatch status that belong to each stage.
_STATUSES = {
    Progress.PLACED: ("PLACED", "NOT_STARTED"),
    Progress.PAID: ("PLACED", "NOT_STARTED"),
    Progress.ACCEPTED: ("ACCEPTED", "NOT_STARTED"),
    Progress.OFFERED: ("READY", "OFFER_PENDING"),
    Progress.ASSIGNED: ("READY", "ASSIGNED"),
    Progress.PICKED_UP: ("PICKED_UP", "ASSIGNED"),
    Progress.DELIVERED: ("DELIVERED", "COMPLETED"),
}


# Says who takes part in a prepared order.
@dataclass(frozen=True)
class SeedOrder:
    """One order to prepare.

    Attributes:
        customer_id: Who ordered.
        restaurant_id: Who cooks.
        rider_id: Who is asked, or who delivers. Unused before OFFERED.
        id: ID of the order.
        offer_id: ID of the offer to the rider.
    """

    customer_id: uuid.UUID
    restaurant_id: uuid.UUID
    rider_id: uuid.UUID
    id: uuid.UUID
    offer_id: uuid.UUID


# Chooses the participants of prepared orders.
def plan_orders(
    count: int,
    customers: Sequence[uuid.UUID],
    restaurants: Sequence[uuid.UUID],
    riders: Sequence[uuid.UUID],
) -> list[SeedOrder]:
    """Spread orders evenly over customers, restaurants and riders.

    Args:
        count: Number of orders.
        customers: Possible customers.
        restaurants: Possible restaurants.
        riders: Possible riders. Each gets at most ``count / len(riders)`` orders,
            rounded up.
    """
    return [
        SeedOrder(
            customer_id=customers[number % len(customers)],
            restaurant_id=restaurants[number % len(restaurants)],
            rider_id=riders[number % len(riders)],
            id=uuid.uuid4(),
            offer_id=uuid.uuid4(),
        )
        for number in range(count)
    ]


# Writes prepared orders with everything that belongs to them.
async def seed_orders(
    connection: asyncpg.Connection,
    orders: Sequence[SeedOrder],
    progress: Progress,
    created_at: Sequence[datetime] | None = None,
    offer_seconds: float = 600,
) -> None:
    """Save orders as if they had come this far through the API.

    Args:
        connection: Connection to a load test database.
        orders: Orders to save.
        progress: How far all of them are.
        created_at: When each was placed. One hour ago when omitted.
        offer_seconds: How long pending offers last.
    """
    now = await connection.fetchval("SELECT clock_timestamp()")
    starts = created_at or [now - timedelta(hours=1)] * len(orders)
    status, dispatch_status = _STATUSES[progress]
    is_paid = progress >= Progress.PAID
    has_rider = progress >= Progress.ASSIGNED
    rows: dict[str, list[tuple]] = {
        name: []
        for name in ("orders", "history", "payments", "events", "jobs", "offers")
    }
    for order, start in zip(orders, starts, strict=True):
        minute = timedelta(minutes=1)
        paid_at, ready_at = start + minute, start + 12 * minute
        rows["orders"].append(
            (
                order.id,
                order.restaurant_id,
                order.rider_id if has_rider else None,
                order.customer_id,
                "1 Load Street",
                28.6,
                77.0,
                status,
                dispatch_status,
                "SUCCEEDED" if is_paid else "PENDING",
                paid_at if is_paid else None,
                _TOTAL,
                f"{SEED_PREFIX}{order.id}",
                _FINGERPRINT,
                start,
                start,
            )
        )
        steps = [("PLACED", start)]
        if progress >= Progress.ACCEPTED:
            steps.append(("ACCEPTED", start + 2 * minute))
        if progress >= Progress.OFFERED:
            steps.append(("READY", ready_at))
        if progress >= Progress.PICKED_UP:
            steps.append(("PICKED_UP", start + 18 * minute))
        if progress >= Progress.DELIVERED:
            steps.append(("DELIVERED", start + 35 * minute))
        previous = None
        for name, changed_at in steps:
            rows["history"].append((uuid.uuid4(), order.id, previous, name, changed_at))
            previous = name
        if is_paid:
            rows["payments"].append(
                (
                    uuid.uuid4(),
                    f"{SEED_PREFIX}{order.id}",
                    order.id,
                    "payment.succeeded",
                    _TOTAL,
                    _FINGERPRINT,
                    paid_at,
                    paid_at,
                )
            )
        if progress < Progress.OFFERED:
            continue
        event_id = uuid.uuid4()
        payload = {
            "order_id": str(order.id),
            "restaurant_id": str(order.restaurant_id),
        }
        rows["events"].append(
            (
                event_id,
                order.id,
                "ORDER_READY_FOR_DISPATCH",
                json.dumps(payload),
                ready_at,
                ready_at,
                ready_at,
                1,
            )
        )
        deadline = now + timedelta(seconds=offer_seconds)
        assigned_at = ready_at + timedelta(seconds=10)
        rows["jobs"].append(
            (
                uuid.uuid4(),
                order.id,
                event_id,
                1,
                ready_at if has_rider else deadline,
                assigned_at if has_rider else None,
                ready_at,
                ready_at,
            )
        )
        rows["offers"].append(
            (
                order.offer_id,
                order.id,
                order.rider_id,
                "ACCEPTED" if has_rider else "PENDING",
                ready_at,
                ready_at + timedelta(seconds=30) if has_rider else deadline,
                assigned_at if has_rider else None,
            )
        )

    tables = {
        "orders": (
            "orders",
            (
                "id restaurant_id rider_id customer_id delivery_address "
                "delivery_latitude delivery_longitude current_status dispatch_status "
                "payment_status paid_at total_amount idempotency_key "
                "request_fingerprint created_at updated_at"
            ),
        ),
        "history": (
            "order_status_history",
            "id order_id previous_status new_status changed_at",
        ),
        "payments": (
            "payment_events",
            (
                "id external_event_id order_id event_type amount request_fingerprint "
                "received_at processed_at"
            ),
        ),
        "events": (
            "outbox_events",
            (
                "id order_id event_type payload created_at published_at available_at "
                "attempt_count"
            ),
        ),
        "jobs": (
            "dispatch_jobs",
            (
                "id order_id event_id offer_round available_at finished_at created_at "
                "updated_at"
            ),
        ),
        "offers": (
            "rider_offers",
            "id order_id rider_id status offered_at expires_at responded_at",
        ),
    }
    async with connection.transaction():
        for name, (table, columns) in tables.items():
            await connection.copy_records_to_table(
                table, records=rows[name], columns=columns.split()
            )


# Fills the database with one or more past days.
async def create_history(connection: asyncpg.Connection, count: int) -> None:
    """Save finished orders, spread over the past at 50,000 orders per day.

    Args:
        connection: Connection to an empty database with the current schema.
        count: Number of orders.
    """
    # The same data every time, so that runs can be compared.
    chance = random.Random(1)
    people: dict[str, list[uuid.UUID]] = {}
    for table, number in (("customers", 5000), ("restaurants", 200), ("riders", 1000)):
        people[table] = [uuid.uuid4() for _ in range(number)]
        extra = {"restaurants": ("address", "latitude", "longitude")}.get(table, ())
        # In the sea, far away from every rider and restaurant of a workload.
        values = ("Past Street", 10.0, 70.0)[: len(extra)]
        await connection.copy_records_to_table(
            table,
            records=[
                (key, f"Past {position}", *values)
                for position, key in enumerate(people[table])
            ],
            columns=["id", "name", *extra],
        )
    now = await connection.fetchval("SELECT now()")
    ages = [(1 + number * 86400 / 50_000) for number in range(count)]
    # Everything has ended an hour ago at the latest.
    starts = [now - timedelta(hours=1, seconds=age) for age in reversed(ages)]
    for table in people.values():
        chance.shuffle(table)
    orders = plan_orders(
        count, people["customers"], people["restaurants"], people["riders"]
    )
    for first in range(0, count, 10_000):
        await seed_orders(
            connection,
            orders[first : first + 10_000],
            Progress.DELIVERED,
            starts[first : first + 10_000],
        )
    # Fresh statistics, so that PostgreSQL chooses the same plans as in operation.
    await connection.execute("VACUUM ANALYZE")
