"""Tests of a restaurant that rejects a paid order, through the real API."""

import asyncio
import logging
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.models import OutboxEvent
from app.models.enums import (
    CancellationReason,
    DispatchStatus,
    OrderStatus,
    PaymentStatus,
    RejectionReason,
)
from tests.integration.dispatch import load_job, load_offers, load_order
from tests.integration.factories import make_rider
from tests.integration.operations import run_workers, start_visit
from tests.integration.order_api import ORDERS_PATH, load_history, make_actor
from tests.integration.refunds import (
    PaidOrder,
    add_paid_order,
    add_paid_orders,
    assert_cancelled,
    load_refund_events,
    load_refunds,
    reject,
    set_status,
)

pytestmark = pytest.mark.integration


# Provides an order that waits for its restaurant.
@pytest.fixture
async def order(engine: AsyncEngine) -> PaidOrder:
    """Return a paid order with two minutes left.

    Args:
        engine: Engine connected to the test database.
    """
    return await add_paid_order(engine)


# Checks that a refused request had no effect.
async def assert_untouched(engine: AsyncEngine, order: PaidOrder) -> None:
    """Fail unless the order still waits for its restaurant, without a refund.

    Args:
        engine: Engine connected to the test database.
        order: Order to look at.
    """
    saved = await load_order(engine, order.id)
    assert saved.current_status is OrderStatus.PLACED
    assert saved.payment_status is PaymentStatus.SUCCEEDED
    assert await load_refunds(engine, order.id) == []


# --- What a rejection does ---


# Checks everything that one request changes.
@pytest.mark.parametrize("reason", RejectionReason)
async def test_rejection_cancels_the_order_and_requests_a_refund(
    client: AsyncClient,
    engine: AsyncEngine,
    order: PaidOrder,
    reason: RejectionReason,
) -> None:
    """One transaction changes the order, its history and the refund."""
    response = await reject(client, order.id, order.restaurant, reason.value)

    assert response.status_code == 200
    body = response.json()
    saved = await assert_cancelled(
        engine, order.id, CancellationReason.RESTAURANT_REJECTED
    )
    assert body["status"] == "CANCELLED"
    assert body["cancellation_reason"] == "RESTAURANT_REJECTED"
    assert body["rejection_reason"] == saved.rejection_reason == reason.value
    assert body["cancelled_at"] is not None
    # Nobody may tell the customer that the money is back before it is.
    assert body["payment_status"] == "REFUND_PENDING"
    assert body["refunded_at"] is None
    # The end of the history is the cancellation, and the refund has its first entry.
    history = await load_history(engine, order.id)
    assert (history[-1].previous_status, history[-1].new_status) == (
        OrderStatus.PLACED,
        OrderStatus.CANCELLED,
    )
    assert await load_refund_events(engine, order.id) == ["REQUESTED"]


# Checks that both sides can read the reason later.
async def test_customer_and_restaurant_see_the_reason(
    client: AsyncClient, order: PaidOrder
) -> None:
    """The order itself and the list of orders both explain what has happened."""
    await reject(client, order.id, order.restaurant, "ITEM_UNAVAILABLE")

    for actor in (order.customer, order.restaurant):
        single = await client.get(f"{ORDERS_PATH}/{order.id}", headers=actor.headers)
        listed = await client.get(
            ORDERS_PATH, params={"status": "CANCELLED"}, headers=actor.headers
        )
        assert single.json()["rejection_reason"] == "ITEM_UNAVAILABLE"
        assert listed.json()["orders"] == [single.json()]


# Checks that no rider ever hears of it.
@pytest.mark.usefixtures("no_old_jobs", "no_old_events")
async def test_rejected_order_is_never_dispatched(
    client: AsyncClient,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    order: PaidOrder,
) -> None:
    """There is no event, no job and no offer, and READY is out of reach."""
    await reject(client, order.id, order.restaurant)

    for status in ("ACCEPTED", "READY"):
        answer = await set_status(client, order.id, order.restaurant, status)
        assert answer.status_code == 409
    await run_workers(engine, redis, settings)

    saved = await load_order(engine, order.id)
    assert (saved.dispatch_status, saved.rider_id) == (DispatchStatus.CANCELLED, None)
    async with AsyncSession(engine) as session:
        events = await session.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.order_id == order.id)
        )
    assert events == 0
    assert await load_job(engine, order.id) is None
    assert await load_offers(engine, order.id) == []


# --- Who may reject, and when ---


# Checks everybody who must not.
@pytest.mark.parametrize("who", ["customer", "other restaurant", "rider"])
async def test_only_its_own_restaurant_may_reject(
    client: AsyncClient, engine: AsyncEngine, order: PaidOrder, who: str
) -> None:
    """A valid token is not enough: the order must belong to the restaurant."""
    actor = {
        "customer": order.customer,
        "other restaurant": (await add_paid_order(engine)).restaurant,
        "rider": make_actor(ActorRole.RIDER),
    }[who]

    assert (await reject(client, order.id, actor)).status_code == 403
    await assert_untouched(engine, order)


# Checks the restaurants of one demonstration, who share a cookie but not their orders.
async def test_restaurants_of_one_demo_cannot_answer_for_each_other(
    client: AsyncClient,
) -> None:
    """Neither accepting nor rejecting works for the restaurant next door."""
    visitor = await start_visit(client)
    order_id = uuid.UUID(await visitor.place_paid())
    for neighbour in visitor.restaurants[1:]:
        rejected = await reject(client, order_id, neighbour)
        accepted = await set_status(client, order_id, neighbour)
        seen = await client.get(ORDERS_PATH, headers=neighbour.headers)
        assert (rejected.status_code, accepted.status_code) == (403, 403)
        assert seen.json()["orders"] == []

    answer = await reject(client, order_id, visitor.restaurant)
    assert answer.status_code == 200


# Checks an order that does not exist.
async def test_unknown_order_is_not_found(
    client: AsyncClient, order: PaidOrder
) -> None:
    """The answer is 404."""
    answer = await reject(client, uuid.uuid4(), order.restaurant)
    assert answer.status_code == 404


# Checks an order for which the restaurant has nothing to decide yet.
async def test_unpaid_order_cannot_be_rejected(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """There is no money to give back, so there is nothing to do."""
    order = await add_paid_order(
        engine, None, payment_status=PaymentStatus.PENDING, paid_at=None
    )

    answer = await reject(client, order.id, order.restaurant)

    assert answer.status_code == 409
    assert answer.json() == {"detail": "Order has not been paid"}
    assert await load_refunds(engine, order.id) == []


# Checks that a promise is kept.
@pytest.mark.parametrize("status", ["ACCEPTED", "READY", "PICKED_UP", "DELIVERED"])
async def test_accepted_order_cannot_be_rejected(
    client: AsyncClient, engine: AsyncEngine, status: str
) -> None:
    """After the acceptance, the customer relies on the restaurant."""
    delivery: dict[str, Any] = {}
    if status in ("PICKED_UP", "DELIVERED"):
        is_done = status == "DELIVERED"
        delivery = {
            "rider": make_rider(),
            "dispatch_status": (
                DispatchStatus.COMPLETED if is_done else DispatchStatus.ASSIGNED
            ),
        }
    order = await add_paid_order(engine, current_status=OrderStatus(status), **delivery)

    answer = await reject(client, order.id, order.restaurant)

    assert answer.status_code == 409
    assert answer.json() == {
        "detail": f"Order cannot change from {status} to CANCELLED"
    }
    assert (await load_order(engine, order.id)).current_status is OrderStatus(status)
    assert await load_refunds(engine, order.id) == []


# Checks the body.
@pytest.mark.parametrize(
    "body", [None, {}, {"reason": None}, {"reason": ""}, {"reason": "I am tired"}]
)
async def test_reason_is_required(
    client: AsyncClient,
    engine: AsyncEngine,
    order: PaidOrder,
    body: dict[str, Any] | None,
) -> None:
    """The restaurant has to choose one of the reasons that the customer can read."""
    answer = await client.post(
        f"{ORDERS_PATH}/{order.id}/reject",
        json=body,
        headers=order.restaurant.headers,
    )

    assert answer.status_code == 422
    await assert_untouched(engine, order)


# --- The same thing twice, and two things at once ---


# Checks a restaurant that clicks again, or whose answer was lost.
async def test_repeated_rejection_changes_nothing(
    client: AsyncClient, engine: AsyncEngine, order: PaidOrder
) -> None:
    """The first reason counts, and there is no second refund."""
    first = await reject(client, order.id, order.restaurant, "RESTAURANT_CLOSED")
    again = await reject(client, order.id, order.restaurant, "KITCHEN_TOO_BUSY")

    assert (first.status_code, again.status_code) == (200, 200)
    assert again.json() == first.json()
    await assert_cancelled(engine, order.id, CancellationReason.RESTAURANT_REJECTED)
    assert await load_refund_events(engine, order.id) == ["REQUESTED"]


# Checks many clicks at the same moment.
async def test_simultaneous_rejections_create_one_refund(
    client: AsyncClient, engine: AsyncEngine, order: PaidOrder
) -> None:
    """Ten identical requests cancel the order once."""
    answers = await asyncio.gather(
        *(reject(client, order.id, order.restaurant) for _ in range(10))
    )

    assert {answer.status_code for answer in answers} == {200}
    await assert_cancelled(engine, order.id, CancellationReason.RESTAURANT_REJECTED)
    assert await load_refund_events(engine, order.id) == ["REQUESTED"]
    assert len(await load_history(engine, order.id)) == 1


# Checks a restaurant that decides in two windows.
async def test_only_one_of_accepting_and_rejecting_wins(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Twenty times both at once: one answer is 200, the other is 409."""
    orders = await add_paid_orders(engine, 20)
    requests = []
    for number, order in enumerate(orders):
        pair = [
            set_status(client, order.id, order.restaurant),
            reject(client, order.id, order.restaurant),
        ]
        # Neither gets a head start on average.
        requests += pair if number % 2 else pair[::-1]

    answers = await asyncio.gather(*requests)

    for number, order in enumerate(orders):
        pair = answers[2 * number : 2 * number + 2]
        accepted, rejected = pair if number % 2 else pair[::-1]
        assert {accepted.status_code, rejected.status_code} == {200, 409}
        saved = await load_order(engine, order.id)
        refunds = await load_refunds(engine, order.id)
        if accepted.status_code == 200:
            assert saved.current_status is OrderStatus.ACCEPTED
            assert saved.payment_status is PaymentStatus.SUCCEEDED
            assert refunds == []
        else:
            await assert_cancelled(
                engine, order.id, CancellationReason.RESTAURANT_REJECTED
            )


# --- What others can read ---


# Checks what ends up in the logs.
async def test_rejection_is_logged_without_private_data(
    client: AsyncClient, order: PaidOrder, caplog: pytest.LogCaptureFixture
) -> None:
    """IDs and the reason are enough. No token and no address appear."""
    with caplog.at_level(logging.INFO):
        await reject(client, order.id, order.restaurant)

    [record] = [
        record
        for record in caplog.records
        if record.message == "Order rejected by its restaurant"
    ]
    assert record.__dict__["order_id"] == str(order.id)
    assert record.__dict__["reason"] == "KITCHEN_TOO_BUSY"
    logged = " ".join(str(record.__dict__) for record in caplog.records)
    assert order.restaurant.token not in logged
    assert "2 Test Street" not in logged


# Checks what developers of a client can read.
async def test_endpoint_is_documented(client: AsyncClient) -> None:
    """Swagger shows the reasons and every possible refusal."""
    document = (await client.get("/openapi.json")).json()

    route = document["paths"]["/api/orders/{order_id}/reject"]["post"]

    assert {"200", "401", "403", "404", "409", "422"} <= set(route["responses"])
    reasons = document["components"]["schemas"]["RejectionReason"]["enum"]
    assert reasons == [reason.value for reason in RejectionReason]
