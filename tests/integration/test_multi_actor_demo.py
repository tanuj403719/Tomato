"""Tests of one demonstration with several customers, restaurants and riders.

Everything goes through the API, and the services of the workers do the rest. Nobody
writes to the database directly.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.models.enums import OrderStatus
from tests.integration.dispatch import load_offers, load_order, make_due
from tests.integration.operations import Visitor, run_workers, start_visit
from tests.integration.order_api import ORDERS_PATH, TestActor
from tests.integration.refunds import (
    FakeProvider,
    load_refund_events,
    make_refund_due,
    make_refunds,
    make_timeouts,
    reject,
)
from tests.integration.tracking import track_path

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events", "no_old_refunds"),
]


# Lets every order be offered to three riders, as in the demonstration.
@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Return the usual settings with three offers at the same time.

    Args:
        settings: Settings of the test.
    """
    return settings.model_copy(update={"dispatch_offer_batch_size": 3})


# Provides a visitor with a new demonstration.
@pytest.fixture
async def visitor(client: AsyncClient) -> AsyncIterator[Visitor]:
    """Yield somebody who has just started a demonstration.

    Args:
        client: Client for the application.
    """
    yield await start_visit(client)


# Reads the own orders of somebody.
async def list_own(visitor: Visitor, actor: TestActor) -> list[dict[str, Any]]:
    """Return the orders that a person sees, oldest first.

    Args:
        visitor: The visitor.
        actor: Who asks.
    """
    answer = await visitor.browser.get(ORDERS_PATH, headers=actor.headers)
    assert answer.status_code == 200
    return answer.json()["orders"][::-1]


# --- Separate people within one demonstration ---


# Checks who sees what.
async def test_everybody_sees_only_their_own_orders(visitor: Visitor) -> None:
    """Three customers order at three restaurants, two of them at the same one."""
    places = [(0, 0), (1, 0), (1, 1), (2, 2)]
    ids = [await visitor.place_paid(*place) for place in places]

    for kind, people in enumerate((visitor.customers, visitor.restaurants)):
        for number, person in enumerate(people):
            seen = await list_own(visitor, person)
            expected = [
                order_id
                for order_id, place in zip(ids, places, strict=True)
                if place[kind] == number
            ]
            assert [order["id"] for order in seen] == expected


# Checks the borders between the customers.
async def test_customers_cannot_use_the_orders_of_each_other(visitor: Visitor) -> None:
    """Reading, following and paying for the order of another customer all fail."""
    order_id = await visitor.place(customer=0)
    other = visitor.customers[1]
    browser = visitor.browser

    answers = [
        await browser.get(f"{ORDERS_PATH}/{order_id}", headers=other.headers),
        await browser.get(track_path(uuid.UUID(order_id)), headers=other.headers),
        await browser.post(
            f"/api/demo/orders/{order_id}/payment",
            headers=other.headers | {"X-Demo-Request": "1"},
        ),
    ]

    assert [answer.status_code for answer in answers] == [403, 403, 403]


# Checks that one cancelled order does not touch the others.
async def test_a_rejection_affects_only_its_own_order(
    visitor: Visitor, engine: AsyncEngine
) -> None:
    """Two customers wait at the same restaurant, and only one of them is unlucky."""
    unlucky = uuid.UUID(await visitor.place_paid(customer=0))
    lucky = uuid.UUID(await visitor.place_paid(customer=1))

    answer = await reject(visitor.browser, unlucky, visitor.restaurant)
    assert answer.status_code == 200
    await visitor.advance(str(lucky), "ACCEPTED", visitor.restaurant)

    assert (await load_order(engine, unlucky)).current_status is OrderStatus.CANCELLED
    assert (await load_order(engine, lucky)).current_status is OrderStatus.ACCEPTED


# --- Riders who carry several orders ---


# Checks dispatch across restaurants, the limit per rider, and what happens afterwards.
async def test_one_rider_serves_several_restaurants(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Three orders from three restaurants fill a rider. The fourth one waits for them.

    Only one rider is online, in the middle of the three restaurants. The fourth order
    gets no offer, because the rider is full. It is searched for again and again, and as
    soon as the rider has delivered something, the offer comes.
    """
    [rider, *_] = visitor.riders
    places = await visitor.browser.get("/api/demo/restaurants")
    kitchens = places.json()["restaurants"]
    middle = {
        "lat": sum(kitchen["latitude"] for kitchen in kitchens) / 3,
        "lng": sum(kitchen["longitude"] for kitchen in kitchens) / 3,
    }
    sent = await visitor.browser.post(
        f"/api/riders/{rider.id}/location", json=middle, headers=rider.headers
    )
    assert sent.status_code == 200
    orders = [await visitor.make_ready(number, number) for number in range(3)]
    await run_workers(engine, redis, settings)
    for order_id in orders:
        await visitor.accept(0, order_id)

    assigned = await list_own(visitor, rider)
    assert {order["restaurant_id"] for order in assigned} == {
        restaurant.id for restaurant in visitor.restaurants
    }
    assert {order["customer_id"] for order in assigned} == {
        customer.id for customer in visitor.customers
    }

    waiting = uuid.UUID(await visitor.make_ready(0, 1))
    await run_workers(engine, redis, settings)
    assert await load_offers(engine, waiting) == []
    # Still full: looking again finds nobody.
    await make_due(engine, waiting)
    await run_workers(engine, redis, settings)
    assert await load_offers(engine, waiting) == []

    await visitor.deliver(0, orders[0])
    await make_due(engine, waiting)
    await run_workers(engine, redis, settings)

    [offer] = await load_offers(engine, waiting)
    assert str(offer.rider_id) == rider.id
    await visitor.accept(0, str(waiting))
    fourth = await load_order(engine, waiting)
    assert str(fourth.rider_id) == rider.id


# Checks many orders and riders at once.
async def test_nine_places_for_ten_orders(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Three riders take nine orders at the same moment. Nobody gets a fourth one."""
    await visitor.go_online(0, 1, 2)
    orders = await asyncio.gather(
        *(visitor.make_ready(number % 3, number // 4) for number in range(10))
    )
    await run_workers(engine, redis, settings)
    browser = visitor.browser

    # Lets a rider try to take everything.
    async def take_all(rider: TestActor) -> int:
        """Accept every offer of a rider, and return how many succeeded.

        Args:
            rider: The rider.
        """
        path = f"/api/riders/{rider.id}/offers"
        offers = (await browser.get(path, headers=rider.headers)).json()
        answers = await asyncio.gather(
            *(
                browser.post(
                    f"{path}/{offer['offer_id']}/accept", headers=rider.headers
                )
                for offer in offers
            )
        )
        assert {answer.status_code for answer in answers} <= {200, 409}
        return sum(answer.status_code == 200 for answer in answers)

    counts = await asyncio.gather(*map(take_all, visitor.riders))

    assert list(counts) == [3, 3, 3]
    riders = [
        (await load_order(engine, uuid.UUID(order_id))).rider_id for order_id in orders
    ]
    assert riders.count(None) == 1


# --- The control center ---


# Checks the numbers about waiting restaurants and refunds.
async def test_overview_shows_deadlines_and_refunds(
    visitor: Visitor,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """Every number comes from the database, and changes when something happens."""

    # Reads the numbers that this test is about.
    async def numbers() -> tuple[int, str | None, dict[str, int]]:
        """Return waiting orders, the first deadline, and the refunds."""
        body = await visitor.look("overview")
        orders = body["orders"]
        return (
            orders["awaiting_acceptance"],
            orders["next_acceptance_deadline"],
            body["refunds"],
        )

    nothing = {"pending": 0, "retrying": 0, "completed": 0, "failed": 0}
    assert await numbers() == (0, None, nothing)

    # An unpaid order waits for its customer, not for its restaurant.
    await visitor.place()
    first = uuid.UUID(await visitor.place_paid(0, 0))
    second = uuid.UUID(await visitor.place_paid(1, 1))
    deadline = (await load_order(engine, first)).acceptance_deadline
    assert deadline is not None
    waiting, next_deadline, refunds = await numbers()
    assert (waiting, refunds) == (2, nothing)
    assert next_deadline == deadline.isoformat().replace("+00:00", "Z")

    await reject(visitor.browser, first, visitor.restaurant)
    waiting, next_deadline, refunds = await numbers()
    assert (waiting, refunds) == (1, nothing | {"pending": 1})
    second_deadline = (await load_order(engine, second)).acceptance_deadline
    assert second_deadline is not None
    assert next_deadline == second_deadline.isoformat().replace("+00:00", "Z")

    provider = FakeProvider(failures=1)
    service = make_refunds(engine, redis, settings, provider)
    await service.process_due_refunds(stop)
    assert (await numbers())[2] == nothing | {"pending": 1, "retrying": 1}

    await make_refund_due(engine, first)
    await service.process_due_refunds(stop)
    assert (await numbers())[2] == nothing | {"completed": 1}

    # The last attempt of the other order fails.
    await reject(visitor.browser, second, visitor.restaurants[1])
    hopeless = settings.model_copy(update={"refund_max_attempts": 1})
    broken = make_refunds(engine, redis, hopeless, FakeProvider(failures=1))
    await broken.process_due_refunds(stop)
    assert (await numbers()) == (0, None, nothing | {"completed": 1, "failed": 1})


# Checks the story of a rejected order.
async def test_activity_and_trace_tell_the_story_of_a_refund(
    visitor: Visitor,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """The rejection, the failed attempt and the refund appear with their reasons."""
    order_id = uuid.UUID(await visitor.place_paid())
    await reject(visitor.browser, order_id, visitor.restaurant, "ITEM_UNAVAILABLE")
    service = make_refunds(engine, redis, settings, FakeProvider(failures=1))
    await service.process_due_refunds(stop)
    await make_refund_due(engine, order_id)
    await service.process_due_refunds(stop)

    # Oldest first.
    activity = (await visitor.look("activity"))["entries"][::-1]
    trace = await visitor.look(f"orders/{order_id}")

    assert [
        (item["kind"], item["order_status"], item["reason"]) for item in activity
    ] == [
        ("STATUS_CHANGED", "PLACED", None),
        ("PAYMENT_RECEIVED", None, None),
        ("STATUS_CHANGED", "CANCELLED", "RESTAURANT_REJECTED: ITEM_UNAVAILABLE"),
        ("REFUND_REQUESTED", None, "RESTAURANT_REJECTED"),
        ("REFUND_ATTEMPT_FAILED", None, "ConnectionError"),
        ("REFUND_SUCCEEDED", None, None),
    ]
    assert trace["order"]["cancellation_reason"] == "RESTAURANT_REJECTED"
    assert trace["event"] is None and trace["search"] is None
    refund = trace["refund"]
    assert refund["amount"] == 500
    assert refund["failures"] == 1
    assert refund["refunded_at"] is not None
    assert [step["type"] for step in refund["steps"]] == await load_refund_events(
        engine, order_id
    )


# Checks that other demonstrations stay invisible.
async def test_refunds_of_another_demo_are_not_shown(
    client: AsyncClient,
    visitor: Visitor,
    engine: AsyncEngine,
    redis: Redis,
    settings: Settings,
    stop: asyncio.Event,
) -> None:
    """A stranger's cancelled order appears in no number, no list and no timeline."""
    order_id = uuid.UUID(await visitor.place_paid())
    await reject(visitor.browser, order_id, visitor.restaurant)
    await make_timeouts(engine, redis, settings).cancel_expired_orders(stop)
    client.cookies.clear()
    stranger = await start_visit(client)

    overview = await stranger.look("overview")
    listed = await stranger.look("orders")
    activity = await stranger.look("activity")
    trace = await stranger.request(f"orders/{order_id}")

    assert set(overview["refunds"].values()) == {0}
    assert overview["orders"]["cancelled"] == 0
    assert listed["orders"] == []
    assert activity["entries"] == []
    assert trace.status_code == 404
