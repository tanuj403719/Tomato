"""Tests that retries never create a second order."""

import asyncio
import uuid
from collections import Counter

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.schemas.orders import CreateOrderRequest
from app.services.orders import fingerprint_order
from tests.integration.database import wait_until_blocked
from tests.integration.factories import make_order
from tests.integration.order_api import (
    TestActor,
    create_actors,
    load_history,
    load_orders,
    order_body,
    place_order,
)

pytestmark = pytest.mark.integration

KEY = "checkout-1"


# Creates one customer and one restaurant.
@pytest.fixture
async def actors(client: AsyncClient) -> tuple[TestActor, TestActor]:
    """Return a customer and a restaurant created through the API.

    Args:
        client: Client for the application.
    """
    [customer] = await create_actors(client, "customers")
    [restaurant] = await create_actors(client, "restaurants")
    return customer, restaurant


# Checks an ordinary retry.
async def test_identical_retry_returns_the_same_order(
    client: AsyncClient, engine: AsyncEngine, actors: tuple[TestActor, TestActor]
) -> None:
    """The retry answers 200 with the same body and adds nothing."""
    customer, restaurant = actors
    body = order_body(restaurant)

    first = await place_order(client, customer, body, KEY)
    # Written differently, but still the same order.
    retry = await place_order(client, customer, body | {"total": "500.00"}, KEY)

    assert (first.status_code, retry.status_code) == (201, 200)
    assert retry.json() == first.json()
    [order] = await load_orders(engine, customer)
    assert len(await load_history(engine, order.id)) == 1


# Checks a key that is reused by mistake.
@pytest.mark.parametrize(
    "changes",
    [
        {"total": 501},
        {"delivery_address": "3 Test Street"},
        {"delivery_location": {"lat": 28.7, "lng": 77.04}},
    ],
    ids=["total", "address", "location"],
)
async def test_same_key_with_other_content_is_a_conflict(
    client: AsyncClient,
    engine: AsyncEngine,
    actors: tuple[TestActor, TestActor],
    changes: dict,
) -> None:
    """The answer is 409 and the original order stays as it was."""
    customer, restaurant = actors
    first = await place_order(client, customer, order_body(restaurant), KEY)

    conflict = await place_order(
        client, customer, order_body(restaurant, **changes), KEY
    )

    assert conflict.status_code == 409
    # The answer must not reveal the original order.
    assert conflict.json().keys() == {"detail"}
    [order] = await load_orders(engine, customer)
    assert str(order.id) == first.json()["id"]
    assert order.total_amount == 500
    assert order.delivery_address == "2 Test Street"
    assert len(await load_history(engine, order.id)) == 1


# Checks that keys of different customers are independent.
async def test_different_customers_can_use_the_same_key(
    client: AsyncClient, engine: AsyncEngine, actors: tuple[TestActor, TestActor]
) -> None:
    """Both customers get their own order."""
    customer, restaurant = actors
    [other] = await create_actors(client, "customers")
    body = order_body(restaurant)

    responses = [
        await place_order(client, person, body, KEY) for person in (customer, other)
    ]

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] != responses[1].json()["id"]


# Checks that new keys mean new orders.
async def test_same_content_with_new_key_is_a_new_order(
    client: AsyncClient, engine: AsyncEngine, actors: tuple[TestActor, TestActor]
) -> None:
    """A customer can deliberately order the same thing twice."""
    customer, restaurant = actors

    for key in ("checkout-1", "checkout-2"):
        response = await place_order(client, customer, order_body(restaurant), key)
        assert response.status_code == 201

    assert len(await load_orders(engine, customer)) == 2


# Checks many identical requests at once.
async def test_simultaneous_identical_requests_create_one_order(
    client: AsyncClient, engine: AsyncEngine, actors: tuple[TestActor, TestActor]
) -> None:
    """One request creates the order and nine return it."""
    customer, restaurant = actors
    body = order_body(restaurant)

    responses = await asyncio.gather(
        *(place_order(client, customer, body, KEY) for _ in range(10))
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 200: 9}
    assert len({r.json()["id"] for r in responses}) == 1
    [order] = await load_orders(engine, customer)
    assert len(await load_history(engine, order.id)) == 1


# Checks many different requests that share a key.
async def test_simultaneous_conflicting_requests_create_one_order(
    client: AsyncClient, engine: AsyncEngine, actors: tuple[TestActor, TestActor]
) -> None:
    """One request wins, and the order matches that request."""
    customer, restaurant = actors

    responses = await asyncio.gather(
        *(
            place_order(client, customer, order_body(restaurant, total=total), KEY)
            for total in range(1, 11)
        )
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 9}
    [order] = await load_orders(engine, customer)
    [winner] = [r.json() for r in responses if r.status_code == 201]
    assert (str(order.id), order.total_amount) == (winner["id"], winner["total"])
    assert len(await load_history(engine, order.id)) == 1


# Checks what a request does while another one is still undecided.
@pytest.mark.parametrize(
    ("first_commits", "status_code"),
    [
        pytest.param(True, 200, id="first-commits"),
        pytest.param(False, 201, id="first-rolls-back"),
    ],
)
async def test_request_waits_for_an_unfinished_one(
    client: AsyncClient,
    engine: AsyncEngine,
    actors: tuple[TestActor, TestActor],
    first_commits: bool,
    status_code: int,
) -> None:
    """It neither fails nor duplicates, whichever way the first one ends."""
    customer, restaurant = actors
    body = order_body(restaurant)
    unfinished = make_order(
        customer_id=uuid.UUID(customer.id),
        restaurant_id=uuid.UUID(restaurant.id),
        idempotency_key=KEY,
        request_fingerprint=fingerprint_order(CreateOrderRequest(**body)),
    )

    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(unfinished)
        await session.flush()
        request = asyncio.create_task(place_order(client, customer, body, KEY))
        await wait_until_blocked(engine)
        assert not request.done()

        if first_commits:
            await session.commit()
        else:
            await session.rollback()

    response = await request
    assert response.status_code == status_code
    assert (response.json()["id"] == str(unfinished.id)) is first_commits
    assert len(await load_orders(engine, customer)) == 1
