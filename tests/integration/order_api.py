"""Helpers for tests that use the order API."""

import time
import uuid
from dataclasses import dataclass
from typing import Any

from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import Actor, ActorRole, create_access_token
from app.models import Order, OrderStatusHistory
from tests.integration.conftest import JWT_SECRET

ORDERS_PATH = "/api/orders"
ACTORS_PATH = "/api/eval/actors"


# Holds one actor created through the API.
@dataclass(frozen=True)
class TestActor:
    """An actor's ID and token.

    Attributes:
        id: ID as text, as it appears in JSON.
        token: The actor's bearer token.
    """

    # Tells Pytest that this class is not a group of tests.
    __test__ = False

    id: str
    token: str

    # Builds the header that authenticates as this actor.
    @property
    def headers(self) -> dict[str, str]:
        """Return the ``Authorization`` header."""
        return {"Authorization": f"Bearer {self.token}"}


# Issues a token that the API itself would not hand out.
def make_actor(
    role: ActorRole = ActorRole.CUSTOMER,
    actor_id: str | None = None,
    age: int = 0,
    secret: str = JWT_SECRET,
    demo_session_id: uuid.UUID | None = None,
) -> TestActor:
    """Return an actor with a token that is valid for one minute.

    Args:
        role: Role written into the token.
        actor_id: ID written into the token; an unknown one when omitted.
        age: How many seconds ago the token was issued.
        secret: Signing secret.
        demo_session_id: Demonstration written into the token, if any.
    """
    new_id = uuid.UUID(actor_id) if actor_id else uuid.uuid4()
    token = create_access_token(
        Actor(id=new_id, role=role, demo_session_id=demo_session_id),
        SecretStr(secret),
        60,
        time.time() - age,
    )
    return TestActor(str(new_id), token)


# Builds a request for actors.
def actors_body(**overrides: Any) -> dict[str, Any]:
    """Return a valid evaluator request for one actor of each kind.

    Args:
        **overrides: Values that replace the defaults.
    """
    body = {
        "riders": 1,
        "restaurants": 1,
        "customers": 1,
        "near": {"lat": 28.61, "lng": 77.03},
        "rider_capacity": 2,
    }
    return body | overrides


# Creates actors of one kind.
async def create_actors(
    client: AsyncClient, kind: str, count: int = 1
) -> list[TestActor]:
    """Create actors through the evaluator API.

    Args:
        client: Client for the application.
        kind: ``customers``, ``restaurants`` or ``riders``.
        count: How many to create.
    """
    counts = {"riders": 0, "restaurants": 0, "customers": 0} | {kind: count}
    response = await client.post(ACTORS_PATH, json=actors_body(**counts))
    assert response.status_code == 201
    return [TestActor(item["id"], item["token"]) for item in response.json()[kind]]


# Builds a request for an order.
def order_body(restaurant: TestActor, **overrides: Any) -> dict[str, Any]:
    """Return a valid order for 500.

    Args:
        restaurant: Restaurant that should prepare it.
        **overrides: Values that replace the defaults.
    """
    body = {
        "restaurant_id": restaurant.id,
        "delivery_address": "2 Test Street",
        "delivery_location": {"lat": 28.62, "lng": 77.04},
        "total": 500,
    }
    return body | overrides


# Sends a request for an order.
async def place_order(
    client: AsyncClient,
    customer: TestActor,
    body: dict[str, Any],
    key: str | None = None,
) -> Response:
    """Place an order as a customer.

    Args:
        client: Client for the application.
        customer: Actor whose token is sent.
        body: Request body.
        key: Idempotency key; a new one when omitted.
    """
    headers = customer.headers | {"Idempotency-Key": key or str(uuid.uuid4())}
    return await client.post(ORDERS_PATH, json=body, headers=headers)


# Loads what the database contains for a customer.
async def load_orders(engine: AsyncEngine, customer: TestActor) -> list[Order]:
    """Return a customer's committed orders.

    Args:
        engine: Engine connected to the test database.
        customer: Customer whose orders to load.
    """
    async with AsyncSession(engine) as session:
        return list(
            await session.scalars(
                select(Order).where(Order.customer_id == uuid.UUID(customer.id))
            )
        )


# Loads the status changes of an order.
async def load_history(
    engine: AsyncEngine, order_id: uuid.UUID
) -> list[OrderStatusHistory]:
    """Return an order's committed history.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose history to load.
    """
    async with AsyncSession(engine) as session:
        return list(
            await session.scalars(
                select(OrderStatusHistory).where(
                    OrderStatusHistory.order_id == order_id
                )
            )
        )


# Counts all rows of a table.
async def count_all(engine: AsyncEngine, model: type) -> int:
    """Return the number of committed rows.

    Args:
        engine: Engine connected to the test database.
        model: Model whose rows are counted.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(select(func.count()).select_from(model))
