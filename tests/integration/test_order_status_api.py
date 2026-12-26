"""Tests of POST /api/orders/{order_id}/status."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.main import create_app
from app.models import Order, OrderStatusHistory, OutboxEvent
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.riders import RiderRepository
from tests.helpers import open_started_client
from tests.integration.database import wait_until_blocked
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    load_history,
    make_actor,
    order_body,
    place_order,
)

pytestmark = pytest.mark.integration

COMPETITORS = 5


# Holds an order and everyone who takes part in it.
@dataclass(frozen=True)
class Scenario:
    """A freshly placed order.

    Attributes:
        id: ID of the order.
        customer: Customer who placed it.
        restaurant: Restaurant that prepares it.
        rider: Rider who is not assigned to it yet.
    """

    id: uuid.UUID
    customer: TestActor
    restaurant: TestActor
    rider: TestActor


# Places an order through the API.
@pytest.fixture
async def order(client: AsyncClient) -> Scenario:
    """Return a new, unpaid order.

    Args:
        client: Client for the application.
    """
    [customer] = await create_actors(client, "customers")
    [restaurant] = await create_actors(client, "restaurants")
    [rider] = await create_actors(client, "riders")
    created = await place_order(client, customer, order_body(restaurant))
    return Scenario(uuid.UUID(created.json()["id"]), customer, restaurant, rider)


# Asks for a status.
async def request_status(
    client: AsyncClient, order: Scenario, actor: TestActor, status: Any
) -> Response:
    """Send a status change with an actor's token.

    Args:
        client: Client for the application.
        order: Order to change.
        actor: Actor whose token is sent.
        status: Value of the ``status`` field.
    """
    return await client.post(
        f"{ORDERS_PATH}/{order.id}/status",
        json={"status": status},
        headers=actor.headers,
    )


# Puts an order directly into a state.
async def set_order(engine: AsyncEngine, order: Scenario, **values: Any) -> None:
    """Change columns of an order without the API.

    The constraints of PostgreSQL still apply, so no impossible state can be
    prepared by accident.

    Args:
        engine: Engine connected to the test database.
        order: Order to change.
        **values: New column values.
    """
    async with AsyncSession(engine) as session, session.begin():
        row = await session.get_one(Order, order.id)
        for name, value in values.items():
            setattr(row, name, value)


# Prepares an order for a certain step.
async def prepare(
    engine: AsyncEngine, order: Scenario, status: str, is_assigned: bool = False
) -> None:
    """Make an order paid and give it a status.

    The assignment is written directly into the database, so these tests do not
    depend on dispatch. ``test_delivery_lifecycle.py`` uses the real way.

    Args:
        engine: Engine connected to the test database.
        order: Order to change.
        status: Status it should have.
        is_assigned: Whether the scenario's rider is assigned.
    """
    values: dict[str, Any] = {
        "payment_status": PaymentStatus.SUCCEEDED,
        "paid_at": datetime.now(UTC),
        "current_status": OrderStatus(status),
    }
    if is_assigned:
        values["rider_id"] = uuid.UUID(order.rider.id)
        values["dispatch_status"] = (
            DispatchStatus.COMPLETED
            if status == "DELIVERED"
            else DispatchStatus.ASSIGNED
        )
    await set_order(engine, order, **values)


# Reads an order as other requests see it.
async def load_order(engine: AsyncEngine, order: Scenario) -> Order:
    """Return the committed state of an order.

    Args:
        engine: Engine connected to the test database.
        order: Order to load.
    """
    async with AsyncSession(engine) as session:
        return await session.get_one(Order, order.id)


# Reads the status changes made after the order was placed.
async def load_changes(
    engine: AsyncEngine, order: Scenario
) -> list[tuple[str | None, str]]:
    """Return pairs of previous and new status, oldest first.

    Args:
        engine: Engine connected to the test database.
        order: Order whose history to load.
    """
    entries = sorted(
        await load_history(engine, order.id), key=lambda entry: entry.changed_at
    )
    assert (entries[0].previous_status, entries[0].new_status) == (None, "PLACED")
    return [(entry.previous_status, entry.new_status) for entry in entries[1:]]


# Reads the events of an order.
async def load_events(engine: AsyncEngine, order: Scenario) -> list[OutboxEvent]:
    """Return the committed outbox events of an order.

    Args:
        engine: Engine connected to the test database.
        order: Order whose events to load.
    """
    async with AsyncSession(engine) as session:
        return list(
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.order_id == order.id)
            )
        )


# --- The normal lifecycle ---


# Checks the whole journey of an order.
async def test_order_goes_through_its_lifecycle(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """Each step returns the new state, and only READY creates an event."""
    await prepare(engine, order, "PLACED")

    accepted = await request_status(client, order, order.restaurant, "ACCEPTED")
    assert accepted.status_code == 200
    body = accepted.json()
    assert (body["id"], body["status"]) == (str(order.id), "ACCEPTED")
    assert await load_events(engine, order) == []

    ready = await request_status(client, order, order.restaurant, "READY")
    assert ready.status_code == 200
    # Nobody is searching for a rider yet, so nothing else may be claimed.
    assert (ready.json()["status"], ready.json()["dispatch_status"]) == (
        "READY",
        "NOT_STARTED",
    )
    assert ready.json()["rider_id"] is None
    assert len(await load_events(engine, order)) == 1

    await prepare(engine, order, "READY", is_assigned=True)
    picked_up = await request_status(client, order, order.rider, "PICKED_UP")
    assert picked_up.status_code == 200
    assert picked_up.json()["dispatch_status"] == "ASSIGNED"

    delivered = await request_status(client, order, order.rider, "DELIVERED")
    assert delivered.status_code == 200
    assert delivered.json()["dispatch_status"] == "COMPLETED"
    assert delivered.json()["rider_id"] == order.rider.id

    # The answer must be what was really saved.
    read = await client.get(f"{ORDERS_PATH}/{order.id}", headers=order.rider.headers)
    assert read.json() == delivered.json()
    assert await load_changes(engine, order) == [
        ("PLACED", "ACCEPTED"),
        ("ACCEPTED", "READY"),
        ("READY", "PICKED_UP"),
        ("PICKED_UP", "DELIVERED"),
    ]
    assert len(await load_events(engine, order)) == 1


# Checks what the dispatch worker will receive.
async def test_ready_event_content(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """The event names the order and restaurant and is waiting to be sent."""
    await prepare(engine, order, "ACCEPTED")

    await request_status(client, order, order.restaurant, "READY")

    [event] = await load_events(engine, order)
    assert event.event_type == "ORDER_READY_FOR_DISPATCH"
    assert event.payload == {
        "order_id": str(order.id),
        "restaurant_id": order.restaurant.id,
    }
    assert event.published_at is None
    assert event.attempt_count == 0


# Checks that delivering makes room for another order.
async def test_delivery_frees_the_riders_capacity(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """A rider for two orders has one place free until the delivery, then two."""
    await prepare(engine, order, "PICKED_UP", is_assigned=True)
    rider_id = uuid.UUID(order.rider.id)
    async with AsyncSession(engine) as session:
        assert await RiderRepository(session).find_free_capacity([rider_id]) == {
            rider_id: 1
        }

    await request_status(client, order, order.rider, "DELIVERED")

    async with AsyncSession(engine) as session:
        assert await RiderRepository(session).find_free_capacity([rider_id]) == {
            rider_id: 2
        }


# --- Refused requests ---


# Checks that nothing was changed.
async def assert_untouched(engine: AsyncEngine, order: Scenario, status: str) -> None:
    """Check the status, and that there is no new history entry or event.

    Args:
        engine: Engine connected to the test database.
        order: Order to check.
        status: Status it must still have.
    """
    assert (await load_order(engine, order)).current_status == status
    assert await load_changes(engine, order) == []
    assert await load_events(engine, order) == []


# Checks that restaurants do not work for free.
async def test_unpaid_order_cannot_be_accepted(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """Accepting an unpaid order is a conflict and changes nothing."""
    response = await request_status(client, order, order.restaurant, "ACCEPTED")

    assert response.status_code == 409
    assert response.json() == {"detail": "Order has not been paid"}
    await assert_untouched(engine, order, "PLACED")


# Checks a selection of impossible steps. The unit tests cover all of them.
@pytest.mark.parametrize(
    ("current", "requested", "role"),
    [
        pytest.param("PLACED", "READY", "restaurant", id="skips-accepted"),
        pytest.param("READY", "DELIVERED", "rider", id="skips-pickup"),
        pytest.param("READY", "ACCEPTED", "restaurant", id="goes-back"),
        pytest.param("DELIVERED", "PICKED_UP", "rider", id="after-delivery"),
        pytest.param("PLACED", "CANCELLED", "customer", id="cancel"),
        pytest.param("ACCEPTED", "PLACED", "restaurant", id="back-to-placed"),
    ],
)
async def test_impossible_steps_are_refused(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Scenario,
    current: str,
    requested: str,
    role: str,
) -> None:
    """The answer names both statuses, and nothing changes."""
    await prepare(
        engine, order, current, is_assigned=current in ("READY", "DELIVERED")
    )

    response = await request_status(client, order, getattr(order, role), requested)

    assert response.status_code == 409
    assert response.json() == {
        "detail": f"Order cannot change from {current} to {requested}"
    }
    await assert_untouched(engine, order, current)


# Checks everyone who may not make the restaurant's or the rider's decisions.
@pytest.mark.parametrize("is_repeated", [False, True])
@pytest.mark.parametrize(
    ("current", "requested"),
    [
        ("PLACED", "ACCEPTED"),
        ("ACCEPTED", "READY"),
        ("READY", "PICKED_UP"),
        ("PICKED_UP", "DELIVERED"),
    ],
)
async def test_only_the_responsible_actor_may_change_the_status(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Scenario,
    current: str,
    requested: str,
    is_repeated: bool,
) -> None:
    """Strangers and other participants get 403, also for the current status."""
    status = requested if is_repeated else current
    await prepare(
        engine,
        order,
        status,
        is_assigned=status in ("PICKED_UP", "DELIVERED") or requested == "PICKED_UP",
    )
    is_restaurant_step = requested in ("ACCEPTED", "READY")
    owner = order.restaurant if is_restaurant_step else order.rider
    owner_role = ActorRole.RESTAURANT if is_restaurant_step else ActorRole.RIDER
    refused = [
        (await create_actors(client, "customers"))[0],
        (await create_actors(client, "restaurants"))[0],
        (await create_actors(client, "riders"))[0],
        order.customer,
        order.rider if is_restaurant_step else order.restaurant,
        # The right ID with the wrong role, and the other way round.
        make_actor(ActorRole.CUSTOMER, owner.id),
        make_actor(owner_role, order.customer.id),
    ]

    for actor in refused:
        response = await request_status(client, order, actor, requested)
        assert response.status_code == 403
    await assert_untouched(engine, order, status)


# Checks that food is never handed to a random rider.
async def test_unassigned_order_cannot_be_picked_up(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """Without an assignment, no rider has access to the order."""
    await prepare(engine, order, "READY")

    response = await request_status(client, order, order.rider, "PICKED_UP")

    assert response.status_code == 403
    assert response.json() == {"detail": "You do not have access to this order"}
    await assert_untouched(engine, order, "READY")


# Checks every way of failing to prove an identity.
@pytest.mark.parametrize(
    ("headers", "detail"),
    [
        pytest.param({}, "Missing bearer token", id="missing"),
        pytest.param({"Authorization": "Bearer x"}, "Invalid token", id="invalid"),
        pytest.param(make_actor(age=3600).headers, "Token has expired", id="expired"),
    ],
)
async def test_valid_token_is_required(
    client: AsyncClient, order: Scenario, headers: dict[str, str], detail: str
) -> None:
    """The answer is 401."""
    response = await client.post(
        f"{ORDERS_PATH}/{order.id}/status", json={"status": "ACCEPTED"}, headers=headers
    )

    assert response.status_code == 401
    assert response.json() == {"detail": detail}


# Checks an order that does not exist.
async def test_unknown_order_is_not_found(client: AsyncClient, order: Scenario) -> None:
    """The answer is 404."""
    response = await client.post(
        f"{ORDERS_PATH}/{uuid.uuid4()}/status",
        json={"status": "ACCEPTED"},
        headers=order.restaurant.headers,
    )

    assert response.status_code == 404


# Checks requests that make no sense.
@pytest.mark.parametrize(
    "body", [{}, {"status": "COOKING"}, {"status": "accepted"}, {"status": None}, []]
)
async def test_malformed_body_is_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Scenario, body: Any
) -> None:
    """Unknown or missing statuses give 422."""
    response = await client.post(
        f"{ORDERS_PATH}/{order.id}/status", json=body, headers=order.restaurant.headers
    )

    assert response.status_code == 422
    await assert_untouched(engine, order, "PLACED")


# --- Repeated and simultaneous requests ---


# Checks that a client can safely retry.
@pytest.mark.parametrize(
    ("current", "requested", "role", "event_count"),
    [
        ("PLACED", "ACCEPTED", "restaurant", 0),
        ("ACCEPTED", "READY", "restaurant", 1),
        ("READY", "PICKED_UP", "rider", 0),
        ("PICKED_UP", "DELIVERED", "rider", 0),
    ],
)
async def test_repeated_request_changes_nothing(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Scenario,
    current: str,
    requested: str,
    role: str,
    event_count: int,
) -> None:
    """The second answer equals the first, with one history entry in total."""
    await prepare(engine, order, current, is_assigned=role == "rider")
    actor = getattr(order, role)

    first = await request_status(client, order, actor, requested)
    second = await request_status(client, order, actor, requested)

    assert (first.status_code, second.status_code) == (200, 200)
    # This includes updated_at.
    assert second.json() == first.json()
    assert await load_changes(engine, order) == [(current, requested)]
    assert len(await load_events(engine, order)) == event_count


# Checks the race that would otherwise start dispatch several times.
async def test_simultaneous_ready_requests_create_one_event(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """Five requests overlap for certain, and exactly one makes the change."""
    await prepare(engine, order, "ACCEPTED")

    # Holding the lock makes sure that all requests have started and are waiting
    # before the first one can continue.
    async with AsyncSession(engine) as blocker, asyncio.TaskGroup() as group:
        await blocker.get_one(Order, order.id, with_for_update=True)
        requests = [
            group.create_task(request_status(client, order, order.restaurant, "READY"))
            for _ in range(COMPETITORS)
        ]
        await wait_until_blocked(engine, COMPETITORS)
        await blocker.rollback()

    responses = [request.result() for request in requests]
    assert [response.status_code for response in responses] == [200] * COMPETITORS
    assert all(response.json() == responses[0].json() for response in responses)
    assert await load_changes(engine, order) == [("ACCEPTED", "READY")]
    assert len(await load_events(engine, order)) == 1


# Checks that a decision uses the state after waiting, not before.
@pytest.mark.parametrize(("payment_commits", "expected"), [(True, 200), (False, 409)])
async def test_acceptance_waits_for_a_running_payment(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Scenario,
    payment_commits: bool,
    expected: int,
) -> None:
    """Accepting depends on whether the payment that holds the lock commits."""
    async with AsyncSession(engine) as payment, asyncio.TaskGroup() as group:
        row = await payment.get_one(Order, order.id, with_for_update=True)
        row.payment_status = PaymentStatus.SUCCEEDED
        row.paid_at = func.now()
        await payment.flush()
        request = group.create_task(
            request_status(client, order, order.restaurant, "ACCEPTED")
        )
        await wait_until_blocked(engine)
        if payment_commits:
            await payment.commit()
        else:
            await payment.rollback()

    assert request.result().status_code == expected


# Checks that reading is possible while a change is running.
async def test_reading_does_not_wait_for_the_lock(
    client: AsyncClient, engine: AsyncEngine, order: Scenario
) -> None:
    """A customer sees the last committed state without delay."""
    async with AsyncSession(engine) as session:
        await session.get_one(Order, order.id, with_for_update=True)
        async with asyncio.timeout(2):
            response = await client.get(
                f"{ORDERS_PATH}/{order.id}", headers=order.customer.headers
            )

    assert response.json()["status"] == "PLACED"


# --- Failures ---


# Makes PostgreSQL refuse new rows of one table.
@asynccontextmanager
async def broken_table(engine: AsyncEngine, table: str) -> AsyncIterator[None]:
    """Let every insert into a table fail while the block runs.

    A real database error tests more than a replaced Python function would: the
    transaction is broken in the same way as in production.

    Args:
        engine: Engine connected to the temporary test database.
        table: Name of the table.
    """
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "CREATE FUNCTION refuse_insert() RETURNS trigger LANGUAGE plpgsql "
                "AS $$ BEGIN RAISE EXCEPTION 'simulated failure'; END $$"
            )
        )
        await connection.execute(
            text(
                f"CREATE TRIGGER refuse_insert BEFORE INSERT ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION refuse_insert()"
            )
        )
    try:
        yield
    finally:
        async with engine.begin() as connection:
            # CASCADE also removes the trigger that uses the function.
            await connection.execute(text("DROP FUNCTION refuse_insert() CASCADE"))


# Checks that all three changes are saved or none.
@pytest.mark.parametrize(
    "table", [OrderStatusHistory.__tablename__, OutboxEvent.__tablename__]
)
async def test_failure_rolls_back_the_whole_change(
    settings: Settings, client: AsyncClient, engine: AsyncEngine, order: Scenario,
    table: str,
) -> None:  # fmt: skip
    """The caller gets an error without details and can try again later."""
    await prepare(engine, order, "ACCEPTED")
    app = create_app(settings)
    # Answers with status 500 like a real server, instead of raising the error.
    transport = ASGITransport(app=app, raise_app_exceptions=False)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as real_client,
        broken_table(engine, table),
    ):
        response = await request_status(real_client, order, order.restaurant, "READY")

    assert (response.status_code, response.text) == (500, "Internal Server Error")
    await assert_untouched(engine, order, "ACCEPTED")

    retry = await request_status(client, order, order.restaurant, "READY")
    assert retry.status_code == 200
    assert await load_changes(engine, order) == [("ACCEPTED", "READY")]
    assert len(await load_events(engine, order)) == 1


# Checks that restaurants can work while Redis is down.
async def test_ready_does_not_need_redis(
    settings: Settings, engine: AsyncEngine, order: Scenario, unused_tcp_port: int
) -> None:
    """The event is stored although nothing listens at the Redis address."""
    await prepare(engine, order, "ACCEPTED")
    without_redis = settings.model_copy(
        update={"redis_url": SecretStr(f"redis://127.0.0.1:{unused_tcp_port}/0")}
    )

    async with open_started_client(create_app(without_redis)) as client:
        health = await client.get("/health")
        response = await request_status(client, order, order.restaurant, "READY")

    assert health.json()["dependencies"] == {"postgres": "up", "redis": "down"}
    assert response.status_code == 200
    assert len(await load_events(engine, order)) == 1


# --- Privacy and documentation ---


# Checks what ends up in the logs.
async def test_changes_are_logged_without_private_data(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Scenario,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only real changes are logged, without tokens or addresses."""
    await prepare(engine, order, "PLACED")

    with caplog.at_level(logging.INFO):
        for _ in range(2):
            await request_status(client, order, order.restaurant, "ACCEPTED")

    [record] = [r for r in caplog.records if r.message == "Order status changed"]
    assert (record.previous_status, record.new_status) == ("PLACED", "ACCEPTED")
    output = "".join(str(vars(record)) for record in caplog.records)
    assert order.restaurant.token not in output
    assert "2 Test Street" not in output


# Checks the public documentation.
async def test_endpoint_is_documented(client: AsyncClient) -> None:
    """Swagger UI shows every possible response and asks for a token."""
    schema = (await client.get("/openapi.json")).json()

    endpoint = schema["paths"][f"{ORDERS_PATH}/{{order_id}}/status"]["post"]
    assert endpoint["responses"].keys() == {"200", "401", "403", "404", "409", "422"}
    assert endpoint["security"]
