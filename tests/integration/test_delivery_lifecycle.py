"""Test of a complete delivery through every part of the system."""

import asyncio
import json
import uuid

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.models import Restaurant
from app.models.enums import DispatchStatus, OrderStatus
from tests.helpers import sign_webhook
from tests.integration.acceptance import accept, count_active_orders
from tests.integration.conftest import WEBHOOK_SECRET
from tests.integration.dispatch import (
    load_job,
    load_order,
    make_consumer,
    make_dispatcher,
    make_due,
)
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    load_history,
    make_actor,
    order_body,
    place_order,
)
from tests.integration.outbox import make_publisher

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]


# Follows orders from the customer to the door.
async def test_two_orders_from_payment_to_delivery(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """A rider with one place delivers one order and only then gets another.

    Nothing is written into the database directly. Publisher, consumer and
    dispatcher are the real ones, started step by step.
    """
    [customer] = await create_actors(client, "customers")
    response = await client.post(
        "/api/eval/actors",
        json={
            "riders": 1,
            "restaurants": 1,
            "customers": 0,
            "near": {"lat": 28.61, "lng": 77.03},
            "rider_capacity": 1,
        },
    )
    actors = response.json()
    restaurant = TestActor(
        actors["restaurants"][0]["id"], actors["restaurants"][0]["token"]
    )
    rider = TestActor(actors["riders"][0]["id"], actors["riders"][0]["token"])
    rider_id = uuid.UUID(rider.id)
    publisher = make_publisher(engine, redis, settings)
    consumer = make_consumer(engine, redis, settings)
    dispatcher = make_dispatcher(engine, redis, settings)

    # Asks for a status and checks the answer.
    async def set_status(
        actor: TestActor, order_id: uuid.UUID, status: str, expected: int = 200
    ) -> None:
        """Change the status of an order through the API.

        Args:
            actor: Who asks.
            order_id: Order to change.
            status: Wanted status.
            expected: Expected status code.
        """
        answer = await client.post(
            f"{ORDERS_PATH}/{order_id}/status",
            json={"status": status},
            headers=actor.headers,
        )
        assert answer.status_code == expected

    # Brings a new order to the riders.
    async def prepare_order() -> uuid.UUID:
        """Place, pay, cook and announce an order.

        Returns:
            ID of the order.
        """
        created = await place_order(client, customer, order_body(restaurant))
        order_id = uuid.UUID(created.json()["id"])
        event = {
            "id": str(uuid.uuid4()),
            "type": "payment.succeeded",
            "data": {"order_id": str(order_id), "amount": 500},
        }
        body = json.dumps(event).encode()
        paid = await client.post(
            "/api/payments/webhook",
            content=body,
            headers={"X-Signature": sign_webhook(body, WEBHOOK_SECRET)},
        )
        assert paid.json() == {"status": "processed"}
        await set_status(restaurant, order_id, "ACCEPTED")
        await set_status(restaurant, order_id, "READY")
        assert (await publisher.publish_batch(stop)).claimed == 1
        assert await consumer.consume(stop)
        assert await dispatcher.process_due_jobs(stop)
        return order_id

    # Reads the rider's offers.
    async def get_offers() -> list[dict]:
        """Return the offers that the rider can accept."""
        answer = await client.get(
            f"/api/riders/{rider_id}/offers", headers=rider.headers
        )
        return answer.json()

    async with AsyncSession(engine) as session:
        place = await session.get_one(Restaurant, uuid.UUID(restaurant.id))
    located = await client.post(
        f"/api/riders/{rider_id}/location",
        json={"lat": place.latitude, "lng": place.longitude},
        headers=rider.headers,
    )
    assert located.status_code == 200

    # The first order, up to the acceptance.
    first = await prepare_order()
    [offer] = await get_offers()
    assert offer["order_id"] == str(first)
    assert (await load_order(engine, first)).dispatch_status is (
        DispatchStatus.OFFER_PENDING
    )
    await set_status(rider, first, "PICKED_UP", expected=403)
    assert (await accept(client, rider_id, offer["offer_id"])).status_code == 200
    order = await load_order(engine, first)
    assert (order.current_status, order.dispatch_status) == (
        OrderStatus.READY,
        DispatchStatus.ASSIGNED,
    )

    # The only place is taken, so the second order finds nobody.
    second = await prepare_order()
    assert await get_offers() == []
    assert (await load_order(engine, second)).dispatch_status is (
        DispatchStatus.SEARCHING
    )

    # Only the assigned rider can deliver.
    stranger = make_actor(ActorRole.RIDER)
    await set_status(stranger, first, "PICKED_UP", expected=403)
    await set_status(rider, first, "PICKED_UP")
    assert await count_active_orders(engine, rider_id) == 1
    await set_status(stranger, first, "DELIVERED", expected=403)
    await set_status(rider, first, "DELIVERED")

    order = await load_order(engine, first)
    assert (order.current_status, order.dispatch_status, order.rider_id) == (
        OrderStatus.DELIVERED,
        DispatchStatus.COMPLETED,
        rider_id,
    )
    assert (await load_job(engine, first)).finished_at is not None
    assert [entry.new_status for entry in await load_history(engine, first)] == [
        OrderStatus.PLACED,
        OrderStatus.ACCEPTED,
        OrderStatus.READY,
        OrderStatus.PICKED_UP,
        OrderStatus.DELIVERED,
    ]

    # The place is free again.
    assert await count_active_orders(engine, rider_id) == 0
    await make_due(engine, second)
    await dispatcher.process_due_jobs(stop)
    [offer] = await get_offers()
    assert offer["order_id"] == str(second)
    assert (await accept(client, rider_id, offer["offer_id"])).status_code == 200
