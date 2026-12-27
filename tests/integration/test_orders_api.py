"""Tests of creating, reading and paying for orders through the API."""

import json
import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import ActorRole
from app.models import Order, OutboxEvent, Rider
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.orders import OrderRepository
from tests.helpers import sign_webhook
from tests.integration.conftest import JWT_SECRET, WEBHOOK_SECRET
from tests.integration.factories import make_assigned_order
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    load_history,
    load_orders,
    make_actor,
    order_body,
    place_order,
)

pytestmark = pytest.mark.integration


# Creates a customer.
@pytest.fixture
async def customer(client: AsyncClient) -> TestActor:
    """Return a customer created through the API.

    Args:
        client: Client for the application.
    """
    return (await create_actors(client, "customers"))[0]


# Creates a restaurant.
@pytest.fixture
async def restaurant(client: AsyncClient) -> TestActor:
    """Return a restaurant created through the API.

    Args:
        client: Client for the application.
    """
    return (await create_actors(client, "restaurants"))[0]


# --- Authentication ---


# Checks every way of failing to prove an identity.
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Authorization": "Bearer"}, id="empty"),
        pytest.param({"Authorization": "Bearer not-a-token"}, id="garbage"),
        pytest.param({"Authorization": "Basic dXNlcjpwYXNz"}, id="other-scheme"),
        pytest.param(make_actor(age=3600).headers, id="expired"),
        pytest.param(make_actor(secret="x" * 40).headers, id="other-secret"),
    ],
)
async def test_requests_without_valid_token_are_rejected(
    client: AsyncClient, restaurant: TestActor, headers: dict[str, str]
) -> None:
    """Both endpoints answer 401 and name the expected credentials."""
    responses = [
        await client.post(
            ORDERS_PATH,
            json=order_body(restaurant),
            headers=headers | {"Idempotency-Key": "key"},
        ),
        await client.get(f"{ORDERS_PATH}/{uuid.uuid4()}", headers=headers),
    ]

    for response in responses:
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"


# Checks that a valid token is not enough without its actor.
async def test_unknown_customer_cannot_order(
    client: AsyncClient, restaurant: TestActor
) -> None:
    """A correctly signed token of a customer who does not exist is refused."""
    response = await place_order(client, make_actor(), order_body(restaurant))

    assert response.status_code == 401


# Checks that only customers can order.
@pytest.mark.parametrize("kind", ["restaurants", "riders"])
async def test_other_roles_cannot_order(
    client: AsyncClient, restaurant: TestActor, kind: str
) -> None:
    """Restaurants and riders are known but not allowed: 403, not 401."""
    [actor] = await create_actors(client, kind)

    response = await place_order(client, actor, order_body(restaurant))

    assert response.status_code == 403


# --- Order creation ---


# Checks the normal case from start to finish.
async def test_customer_creates_order(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
) -> None:
    """The order is saved with its defaults and one history entry."""
    response = await place_order(client, customer, order_body(restaurant, total=249.5))

    assert response.status_code == 201
    result = response.json()
    [order] = await load_orders(engine, customer)
    assert order.current_status is OrderStatus.PLACED
    assert order.payment_status is PaymentStatus.PENDING
    assert order.dispatch_status is DispatchStatus.NOT_STARTED
    assert order.rider_id is None
    assert order.paid_at is None
    assert order.total_amount == Decimal("249.50")
    # Removing the dates leaves only values that are known in advance.
    assert result.pop("created_at") and result.pop("updated_at")
    assert result == {
        "id": str(order.id),
        "status": "PLACED",
        "total": 249.5,
        "payment_status": "PENDING",
        "dispatch_status": "NOT_STARTED",
        "customer_id": customer.id,
        "restaurant_id": restaurant.id,
        "rider_id": None,
        "delivery_address": "2 Test Street",
        "delivery_location": {"lat": 28.62, "lng": 77.04},
        "paid_at": None,
        # Nothing of this is known before the customer pays or somebody cancels.
        "acceptance_deadline": None,
        "cancelled_at": None,
        "cancellation_reason": None,
        "rejection_reason": None,
        "refunded_at": None,
    }
    [entry] = await load_history(engine, order.id)
    assert (entry.previous_status, entry.new_status) == (None, OrderStatus.PLACED)


# Checks that nobody can order in someone else's name.
async def test_customer_id_in_the_body_is_ignored(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
) -> None:
    """The order belongs to the token's customer, whatever the body says."""
    [victim] = await create_actors(client, "customers")

    response = await place_order(
        client, customer, order_body(restaurant, customer_id=victim.id)
    )

    assert response.json()["customer_id"] == customer.id
    assert await load_orders(engine, victim) == []


# Checks orders for a restaurant that does not exist.
async def test_unknown_restaurant_is_rejected(
    client: AsyncClient, engine: AsyncEngine, customer: TestActor
) -> None:
    """The answer is 404 and nothing is saved."""
    response = await place_order(
        client, customer, order_body(make_actor(ActorRole.RESTAURANT))
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Restaurant not found"}
    assert await load_orders(engine, customer) == []


# Checks requests with invalid content.
@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"restaurant_id": "42"}, "restaurant_id"),
        ({"delivery_address": ""}, "delivery_address"),
        ({"delivery_address": "   "}, "delivery_address"),
        ({"delivery_address": "x" * 501}, "delivery_address"),
        ({"delivery_address": "a\x00b"}, "delivery_address"),
        ({"delivery_address": None}, "delivery_address"),
        ({"delivery_location": {"lat": 91, "lng": 0}}, "lat"),
        ({"delivery_location": {"lat": 0, "lng": 181}}, "lng"),
        ({"delivery_location": {"lat": float("nan"), "lng": 0}}, "lat"),
        ({"delivery_location": {"lat": True, "lng": 0}}, "lat"),
        ({"total": 0}, "total"),
        ({"total": -1}, "total"),
        ({"total": 1.234}, "total"),
        ({"total": 100_000_000}, "total"),
        ({"total": float("nan")}, "total"),
        ({"total": float("inf")}, "total"),
        ({"total": "free"}, "total"),
        ({"total": True}, "total"),
    ],
)
async def test_invalid_orders_are_rejected(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
    overrides: dict[str, Any],
    field: str,
) -> None:
    """The answer names the field but does not repeat its value."""
    # json.dumps writes NaN, which HTTPX itself would refuse to send.
    content = json.dumps(order_body(restaurant, **overrides))
    headers = customer.headers | {
        "Idempotency-Key": "key",
        "Content-Type": "application/json",
    }

    response = await client.post(ORDERS_PATH, content=content, headers=headers)

    assert response.status_code == 422
    [error] = response.json()["detail"]
    assert error["loc"][-1] == field
    assert error.keys() == {"type", "loc", "msg"}
    assert await load_orders(engine, customer) == []


# Checks the header that makes retries safe.
@pytest.mark.parametrize("key", [None, "", "x" * 256, "has space"])
async def test_missing_or_invalid_key_is_rejected(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
    key: str | None,
) -> None:
    """Without a usable key, no order is created."""
    headers = customer.headers | ({} if key is None else {"Idempotency-Key": key})

    response = await client.post(
        ORDERS_PATH, json=order_body(restaurant), headers=headers
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["header", "Idempotency-Key"]
    assert await load_orders(engine, customer) == []


# Checks that an order never exists without its history.
async def test_failure_rolls_back_the_order(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the history cannot be written, the order is undone and can be retried."""

    # Stands in for a crash after the order was inserted.
    async def fail(_self: OrderRepository, _order: Order) -> None:
        """Raise an error instead of writing the history.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("simulated failure")

    body = order_body(restaurant)
    with monkeypatch.context() as patch:
        patch.setattr(OrderRepository, "add_initial_history", fail)
        with pytest.raises(RuntimeError, match="simulated failure"):
            await place_order(client, customer, body, "key")
    assert await load_orders(engine, customer) == []

    assert (await place_order(client, customer, body, "key")).status_code == 201


# --- Reading orders ---


# Checks who may read an order that has no rider yet.
async def test_order_is_visible_only_to_those_involved(
    client: AsyncClient, customer: TestActor, restaurant: TestActor
) -> None:
    """Its customer and restaurant can read it; others of any role cannot."""
    created = (await place_order(client, customer, order_body(restaurant))).json()
    path = f"{ORDERS_PATH}/{created['id']}"
    # Same IDs but another role: only the pair of ID and role may count.
    impostors = [
        make_actor(ActorRole.RIDER, customer.id),
        make_actor(ActorRole.RESTAURANT, customer.id),
        make_actor(ActorRole.CUSTOMER, restaurant.id),
    ]
    strangers = [
        (await create_actors(client, kind))[0]
        for kind in ("customers", "restaurants", "riders")
    ]

    for actor in (customer, restaurant):
        response = await client.get(path, headers=actor.headers)
        assert response.status_code == 200
        assert response.json() == created
    for actor in strangers + impostors:
        response = await client.get(path, headers=actor.headers)
        assert response.status_code == 403
        assert response.json() == {"detail": "You do not have access to this order"}


# Checks access for riders.
async def test_only_the_assigned_rider_can_read_the_order(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Assignment gives one rider access, and the response names them."""
    assigned, other = await create_actors(client, "riders", count=2)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        rider = await session.get_one(Rider, uuid.UUID(assigned.id))
        order = make_assigned_order(rider=rider)
        session.add(order)
        await session.commit()
    path = f"{ORDERS_PATH}/{order.id}"

    allowed = await client.get(path, headers=assigned.headers)
    refused = await client.get(path, headers=other.headers)

    assert allowed.status_code == 200
    assert allowed.json()["rider_id"] == assigned.id
    assert refused.status_code == 403


# Checks IDs that do not lead to an order.
@pytest.mark.parametrize(
    ("order_id", "status_code"), [(str(uuid.uuid4()), 404), ("42", 422)]
)
async def test_order_that_cannot_be_found(
    client: AsyncClient, customer: TestActor, order_id: str, status_code: int
) -> None:
    """An unknown ID is 404; something that is not an ID is 422."""
    response = await client.get(f"{ORDERS_PATH}/{order_id}", headers=customer.headers)

    assert response.status_code == status_code


# --- Payment ---


# Checks that the payment webhook accepts orders created through the API.
@pytest.mark.parametrize("total", [500, 249.99, 0.1, 99999999.99])
async def test_order_can_be_paid(
    client: AsyncClient,
    engine: AsyncEngine,
    customer: TestActor,
    restaurant: TestActor,
    total: float,
) -> None:
    """Paying the returned total changes the payment state and nothing else."""
    created = (
        await place_order(client, customer, order_body(restaurant, total=total))
    ).json()
    event = {
        "id": f"payment_event_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        # Exactly the total from the response, as an evaluator would send it.
        "data": {"order_id": created["id"], "amount": created["total"]},
    }
    raw_body = json.dumps(event).encode()

    payment = await client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"X-Signature": sign_webhook(raw_body, WEBHOOK_SECRET)},
    )

    assert payment.json() == {"status": "processed"}
    order = (
        await client.get(f"{ORDERS_PATH}/{created['id']}", headers=customer.headers)
    ).json()
    # From now on, the restaurant has two minutes.
    time_to_accept = datetime.fromisoformat(
        order["acceptance_deadline"]
    ) - datetime.fromisoformat(order["paid_at"])
    assert time_to_accept == timedelta(seconds=120)
    assert order == created | {
        "payment_status": "SUCCEEDED",
        "paid_at": order["paid_at"],
        "acceptance_deadline": order["acceptance_deadline"],
        "updated_at": order["updated_at"],
    }
    assert (order["status"], order["dispatch_status"]) == ("PLACED", "NOT_STARTED")
    order_id = uuid.UUID(created["id"])
    assert len(await load_history(engine, order_id)) == 1
    async with AsyncSession(engine) as session:
        events = await session.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(OutboxEvent.order_id == order_id)
        )
    assert events == 0


# --- Privacy and documentation ---


# Checks what ends up in the logs.
async def test_tokens_and_addresses_are_not_logged(
    client: AsyncClient,
    customer: TestActor,
    restaurant: TestActor,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neither successful nor rejected requests leave private data behind."""
    body = order_body(restaurant, delivery_address="Private Street 7")
    expired = make_actor(age=3600)

    with caplog.at_level(logging.DEBUG):
        assert (await place_order(client, customer, body)).status_code == 201
        assert (await place_order(client, expired, body)).status_code == 401

    output = "".join(str(vars(record)) for record in caplog.records)
    assert "Order created" in output
    for private in (customer.token, expired.token, JWT_SECRET, "Private Street"):
        assert private not in output


# Checks the public documentation.
async def test_api_is_documented(client: AsyncClient) -> None:
    """Swagger UI can authenticate and shows every possible response."""
    schema = (await client.get("/openapi.json")).json()

    [scheme] = schema["components"]["securitySchemes"].values()
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    create = schema["paths"][ORDERS_PATH]["post"]
    read = schema["paths"][f"{ORDERS_PATH}/{{order_id}}"]["get"]
    assert create["responses"].keys() == {
        "200", "201", "401", "403", "404", "409", "422",
    }  # fmt: skip
    assert read["responses"].keys() == {"200", "401", "403", "404", "422"}
    assert create["security"] and read["security"]
    # The webhook has its own kind of authentication and needs no token.
    assert "security" not in schema["paths"]["/api/payments/webhook"]["post"]
