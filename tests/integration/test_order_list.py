"""Tests of listing orders page by page."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import ActorRole
from app.models import Order
from app.models.enums import OrderStatus
from tests.integration.factories import (
    make_assigned_order,
    make_ready_order,
    make_rider,
)
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    make_actor,
    order_body,
    place_order,
)

pytestmark = pytest.mark.integration


# Asks for a page.
async def list_orders(client: AsyncClient, actor: TestActor, **params: Any) -> Response:
    """Request a list of orders.

    Args:
        client: Client for the application.
        actor: Actor whose token is sent.
        **params: Query parameters.
    """
    return await client.get(ORDERS_PATH, params=params, headers=actor.headers)


# Creates a customer with several orders.
async def place_orders(
    client: AsyncClient, count: int
) -> tuple[TestActor, TestActor, list[str]]:
    """Place orders one after another.

    Args:
        client: Client for the application.
        count: How many orders to place.

    Returns:
        The customer, the restaurant and the order IDs, oldest first.
    """
    (customer,) = await create_actors(client, "customers")
    (restaurant,) = await create_actors(client, "restaurants")
    ids = []
    for _ in range(count):
        response = await place_order(client, customer, order_body(restaurant))
        ids.append(response.json()["id"])
    return customer, restaurant, ids


# Changes orders directly in the database.
async def set_values(engine: AsyncEngine, ids: list[str], **values: Any) -> None:
    """Update columns without going through the API.

    Args:
        engine: Engine connected to the test database.
        ids: Orders to change.
        **values: New column values.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id.in_([uuid.UUID(order_id) for order_id in ids]))
            .values(**values)
        )


# Checks the content and the sequence of a list.
async def test_customer_and_restaurant_see_their_orders(client: AsyncClient) -> None:
    """Both see the same orders, newest first, in the format of a single order."""
    customer, restaurant, ids = await place_orders(client, 3)

    for actor in (customer, restaurant):
        body = (await list_orders(client, actor)).json()

        assert [item["id"] for item in body["orders"]] == ids[::-1]
        assert body["next_cursor"] is None
        single = await client.get(f"{ORDERS_PATH}/{ids[-1]}", headers=actor.headers)
        assert body["orders"][0] == single.json()


# Checks that nobody can look at the orders of others.
async def test_other_actors_see_nothing(client: AsyncClient) -> None:
    """Asking for somebody else's orders returns the caller's own, which are none."""
    customer, restaurant, _ = await place_orders(client, 1)
    (other_customer,) = await create_actors(client, "customers")
    (other_restaurant,) = await create_actors(client, "restaurants")
    # The right ID, but in the wrong role.
    impostor = make_actor(ActorRole.RESTAURANT, customer.id)

    for actor in (other_customer, other_restaurant, impostor):
        response = await list_orders(
            client, actor, customer_id=customer.id, restaurant_id=restaurant.id
        )

        assert response.json() == {"orders": [], "next_cursor": None}


# Checks who may use the endpoint at all.
async def test_list_needs_a_token(client: AsyncClient) -> None:
    """Without a token the answer is 401."""
    assert (await client.get(ORDERS_PATH)).status_code == 401


# Checks what a rider sees.
async def test_rider_sees_only_assigned_orders(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """The list has the rider's own orders, page by page, and nobody else's."""
    rider = make_rider()
    orders = [make_assigned_order(rider=rider) for _ in range(3)]
    async with AsyncSession(engine, expire_on_commit=False) as session:
        # The last two belong to another rider and to nobody.
        session.add_all([*orders, make_assigned_order(), make_ready_order()])
        await session.commit()
    actor = make_actor(ActorRole.RIDER, str(rider.id))

    first = (await list_orders(client, actor, limit=2)).json()
    second = (
        await list_orders(client, actor, limit=2, cursor=first["next_cursor"])
    ).json()

    found = [item["id"] for item in first["orders"] + second["orders"]]
    assert sorted(found) == sorted(str(order.id) for order in orders)
    assert second["next_cursor"] is None
    # A parameter cannot change whose orders are shown.
    other = make_actor(ActorRole.RIDER)
    answer = await list_orders(client, other, rider_id=str(rider.id))
    assert answer.json()["orders"] == []


# Checks that every order appears exactly once.
@pytest.mark.parametrize("limit", [1, 2, 3, 5])
async def test_pages_are_complete(
    client: AsyncClient, engine: AsyncEngine, limit: int
) -> None:
    """Also with equal creation times, no order is skipped or repeated."""
    customer, _, ids = await place_orders(client, 5)
    # Three orders of the same moment, so that pages have to end between them.
    await set_values(engine, ids[1:4], created_at=datetime.now(UTC))

    found: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    for _ in range(6):
        body = (await list_orders(client, customer, **params)).json()
        assert 1 <= len(body["orders"]) <= limit
        found += [item["id"] for item in body["orders"]]
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]

    assert len(found) == 5
    assert set(found) == set(ids)


# Checks the advantage over counting from the start of the list.
async def test_new_orders_do_not_move_the_next_page(client: AsyncClient) -> None:
    """An order placed between two pages does not make another one appear twice."""
    customer, restaurant, ids = await place_orders(client, 4)
    first = (await list_orders(client, customer, limit=2)).json()

    await place_order(client, customer, order_body(restaurant))
    second = (
        await list_orders(client, customer, limit=2, cursor=first["next_cursor"])
    ).json()

    assert [item["id"] for item in second["orders"]] == [ids[1], ids[0]]


# Checks that a cursor is only a place, not a permission.
async def test_foreign_cursor_reveals_nothing(client: AsyncClient) -> None:
    """With another customer's cursor, the caller still sees only their own orders."""
    customer, _, _ = await place_orders(client, 2)
    cursor = (await list_orders(client, customer, limit=1)).json()["next_cursor"]
    (stranger,) = await create_actors(client, "customers")

    response = await list_orders(client, stranger, cursor=cursor)

    assert response.json()["orders"] == []


# Checks the filter, also together with pages.
async def test_filter_by_status(client: AsyncClient, engine: AsyncEngine) -> None:
    """Only orders with one of the wanted statuses are returned."""
    customer, _, ids = await place_orders(client, 4)
    await set_values(engine, ids[:2], current_status=OrderStatus.CANCELLED)

    placed = await list_orders(client, customer, status="PLACED")
    cancelled = await list_orders(client, customer, status="CANCELLED", limit=1)
    both = await list_orders(client, customer, status=["PLACED", "CANCELLED"])
    none = await list_orders(client, customer, status="DELIVERED")

    assert [item["id"] for item in placed.json()["orders"]] == [ids[3], ids[2]]
    assert [item["id"] for item in cancelled.json()["orders"]] == [ids[1]]
    assert cancelled.json()["next_cursor"] is not None
    assert len(both.json()["orders"]) == 4
    assert none.json()["orders"] == []


# Checks that unusable values are explained.
@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 51},
        {"limit": "many"},
        {"status": "EATEN"},
        {"status": ["PLACED"] * 7},
        {"cursor": "nonsense"},
        {"cursor": ""},
        {"cursor": "x" * 201},
    ],
)
async def test_invalid_parameters(client: AsyncClient, params: dict[str, Any]) -> None:
    """The answer is 422, never a server error."""
    response = await list_orders(client, make_actor(), **params)

    assert response.status_code == 422


# Checks that old orders are found as well.
async def test_cursor_reaches_old_orders(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """The date in the cursor is exact, whatever the age of the order."""
    customer, _, ids = await place_orders(client, 3)
    for age, order_id in enumerate(ids):
        long_ago = datetime(2020, 1, 1, tzinfo=UTC) - timedelta(microseconds=age)
        await set_values(engine, [order_id], created_at=long_ago)

    first = (await list_orders(client, customer, limit=1)).json()
    rest = (await list_orders(client, customer, cursor=first["next_cursor"])).json()

    assert [first["orders"][0]["id"]] == [ids[0]]
    assert [item["id"] for item in rest["orders"]] == ids[1:]
