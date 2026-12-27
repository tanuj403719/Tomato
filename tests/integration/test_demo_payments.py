"""Tests of the simulated payment and the way of an order to READY."""

import asyncio
import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole
from app.models import Order, OutboxEvent, PaymentEvent
from app.repositories.payments import PaymentRepository
from tests.helpers import sign_webhook
from tests.integration.conftest import WEBHOOK_SECRET
from tests.integration.demo import (
    DEMO_HEADER,
    SESSION_PATH,
    open_browser,
    open_demo_app,
    order,
    pay,
    start_demo,
)
from tests.integration.order_api import (
    TestActor,
    create_actors,
    make_actor,
    order_body,
    place_order,
)

pytestmark = pytest.mark.integration


# Loads what was recorded about payments.
async def load_events(engine: AsyncEngine, order_id: str) -> list[PaymentEvent]:
    """Return the committed payment events of an order.

    Args:
        engine: Engine connected to the test database.
        order_id: Order whose events to load.
    """
    async with AsyncSession(engine) as session:
        return list(
            await session.scalars(
                select(PaymentEvent).where(PaymentEvent.order_id == uuid.UUID(order_id))
            )
        )


# Asks for a status change.
async def change_status(
    browser: AsyncClient, actor: TestActor, order_id: str, status: str
) -> tuple[int, dict]:
    """Return the status code and the body of the answer.

    Args:
        browser: The visitor's browser.
        actor: Actor whose token is sent.
        order_id: Order to change.
        status: Status to ask for.
    """
    response = await browser.post(
        f"/api/orders/{order_id}/status", json={"status": status}, headers=actor.headers
    )
    return response.status_code, response.json()


# Checks that a payment has the effect of a real one, and no other.
async def test_payment_marks_the_order_as_paid(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """The order is paid, still PLACED, and the event has the exact amount."""
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant, total=349.99)

    response = await pay(client, customer, placed["id"])

    assert response.status_code == 200
    paid = response.json()
    assert paid["payment_status"] == "SUCCEEDED"
    assert paid["paid_at"] is not None
    # Paying is not accepting, and it does not look for a rider.
    assert (paid["status"], paid["dispatch_status"]) == ("PLACED", "NOT_STARTED")
    (event,) = await load_events(engine, placed["id"])
    assert str(event.amount) == "349.99"
    assert event.external_event_id == f"demo_payment_{placed['id']}"


# Checks a mistake that once appeared only now and then.
async def test_answer_does_not_depend_on_the_garbage_collector(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The times are known even if the order is still in the memory of the request.

    Python usually forgets the order between the payment and the answer, and then it is
    loaded again. If Python is busy, it does not. The payment had worked, but the
    visitor got an error 503. Here, somebody holds on to the order on purpose.
    """
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant)
    real_mark = PaymentRepository.mark_order_paid
    kept = []

    # Works as usual, and keeps the order.
    async def mark_and_keep(
        self: PaymentRepository, paid_order: Order, *values: Any
    ) -> None:
        """Remember the object that the request works with.

        Args:
            self: Repository that was called.
            paid_order: Order that is paid.
            *values: Everything else.
        """
        kept.append(paid_order)
        await real_mark(self, paid_order, *values)

    monkeypatch.setattr(PaymentRepository, "mark_order_paid", mark_and_keep)

    response = await pay(client, customer, placed["id"])

    assert len(kept) == 1
    assert response.status_code == 200
    assert response.json()["acceptance_deadline"] is not None


# Checks that impatient clicking has no further effect.
async def test_repeated_payments_have_one_effect(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Ten payments at once and one more later record a single event."""
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant)

    responses = await asyncio.gather(
        *(pay(client, customer, placed["id"]) for _ in range(10))
    )
    responses.append(await pay(client, customer, placed["id"]))

    assert {response.status_code for response in responses} == {200}
    assert len({response.json()["paid_at"] for response in responses}) == 1
    assert len(await load_events(engine, placed["id"])) == 1


# Checks that the browser cannot influence what is paid.
async def test_browser_cannot_choose_the_amount(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Values sent along are ignored; the price comes from the database."""
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant, total=500)

    response = await pay(
        client,
        customer,
        placed["id"],
        json={"amount": 1, "data": {"amount": 1}, "id": "evt", "total": 1},
        params={"amount": 1},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 500
    (event,) = await load_events(engine, placed["id"])
    assert str(event.amount) == "500.00"


# Checks that sessions cannot pay for each other.
async def test_order_of_another_session_is_refused(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Neither the own token nor the other customer's token helps."""
    async with (
        open_demo_app(settings) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        customer, _ = await start_demo(browser)
        other_customer, other_restaurant = await start_demo(other)
        foreign = await order(other, other_customer, other_restaurant)

        with_own_token = await pay(browser, customer, foreign["id"])
        with_other_token = await pay(browser, other_customer, foreign["id"])

    assert (with_own_token.status_code, with_other_token.status_code) == (403, 403)
    assert await load_events(engine, foreign["id"]) == []


# Checks that a token must belong to the session of the cookie.
async def test_token_of_another_session_is_refused(
    settings: Settings, engine: AsyncEngine
) -> None:
    """The cookie is that of one session, the token and the order are of another."""
    async with (
        open_demo_app(settings) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        await start_demo(browser)
        other_customer, other_restaurant = await start_demo(other)
        placed = await order(other, other_customer, other_restaurant)

        response = await pay(browser, other_customer, placed["id"])

    assert response.status_code == 403
    assert await load_events(engine, placed["id"]) == []


# Checks that the simulation is limited to the demo's own restaurant.
async def test_order_at_another_restaurant_is_refused(client: AsyncClient) -> None:
    """There can be no such order, so there is nothing to pay for."""
    customer, _ = await start_demo(client)
    (stranger,) = await create_actors(client, "restaurants")

    response = await place_order(client, customer, order_body(stranger))

    assert response.status_code == 404


# Checks each of the conditions separately.
async def test_payment_needs_session_token_and_header(client: AsyncClient) -> None:
    """Leaving out any of the three leads to a refusal."""
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant)
    path = f"/api/demo/orders/{placed['id']}/payment"

    no_token = await client.post(path, headers=DEMO_HEADER)
    no_header = await client.post(path, headers=customer.headers)
    wrong_role = await pay(client, restaurant, placed["id"])
    expired = make_actor(ActorRole.CUSTOMER, customer.id, age=3600)
    old_token = await pay(client, expired, placed["id"])
    unknown = await pay(client, customer, str(uuid.uuid4()))
    await client.delete(SESSION_PATH, headers=DEMO_HEADER)
    no_session = await pay(client, customer, placed["id"])

    statuses = [
        response.status_code
        for response in (no_token, no_header, wrong_role, old_token, unknown)
    ]
    assert statuses == [401, 403, 403, 401, 404]
    assert no_session.status_code == 401
    assert no_session.json() == {"detail": "There is no active demo session"}


# Checks that both ways to pay fit together.
async def test_external_webhook_still_works(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """A signed webhook pays for a demo order; simulating it later changes nothing."""
    customer, restaurant = await start_demo(client)
    placed = await order(client, customer, restaurant)
    body = json.dumps(
        {
            "id": f"external_{placed['id']}",
            "type": "payment.succeeded",
            "data": {"order_id": placed["id"], "amount": 500},
        }
    ).encode()

    webhook = await client.post(
        "/api/payments/webhook",
        content=body,
        headers={"X-Signature": sign_webhook(body, WEBHOOK_SECRET)},
    )
    simulated = await pay(client, customer, placed["id"])

    assert webhook.json() == {"status": "processed"}
    assert simulated.status_code == 200
    stored = await client.get(f"/api/orders/{placed['id']}", headers=customer.headers)
    assert simulated.json()["paid_at"] == stored.json()["paid_at"]


# Checks both ways at the same moment, which is where outdated data would show.
async def test_webhook_and_simulation_at_once(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """Whichever comes first pays; everybody reports the same, single payment time."""
    customer, restaurant = await start_demo(client)
    for number in range(5):
        placed = await order(client, customer, restaurant)
        body = json.dumps(
            {
                "id": f"external_{number}_{placed['id']}",
                "type": "payment.succeeded",
                "data": {"order_id": placed["id"], "amount": 500},
            }
        ).encode()
        signature = {"X-Signature": sign_webhook(body, WEBHOOK_SECRET)}

        webhook, *simulated = await asyncio.gather(
            client.post("/api/payments/webhook", content=body, headers=signature),
            *(pay(client, customer, placed["id"]) for _ in range(4)),
        )

        assert webhook.json()["status"] in {"processed", "already_paid"}
        stored = await client.get(
            f"/api/orders/{placed['id']}", headers=customer.headers
        )
        times = {response.json()["paid_at"] for response in simulated}
        assert times == {stored.json()["paid_at"]} != {None}


# Checks the whole demonstration, as a visitor would do it.
async def test_order_reaches_ready(client: AsyncClient, engine: AsyncEngine) -> None:
    """Only a paid order can be accepted, and READY hands it over to dispatch."""
    customer, restaurant = await start_demo(client)
    order_id = (await order(client, customer, restaurant))["id"]

    unpaid, _ = await change_status(client, restaurant, order_id, "ACCEPTED")
    await pay(client, customer, order_id)
    too_early, _ = await change_status(client, restaurant, order_id, "READY")
    by_customer, _ = await change_status(client, customer, order_id, "ACCEPTED")
    accepted, _ = await change_status(client, restaurant, order_id, "ACCEPTED")
    ready, body = await change_status(client, restaurant, order_id, "READY")
    picked_up, _ = await change_status(client, restaurant, order_id, "PICKED_UP")

    assert (unpaid, too_early, by_customer) == (409, 409, 403)
    assert (accepted, ready, body["status"]) == (200, 200, "READY")
    # Only a rider may collect the food.
    assert picked_up == 403
    async with AsyncSession(engine) as session:
        events = await session.scalars(
            select(OutboxEvent).where(OutboxEvent.order_id == uuid.UUID(order_id))
        )
        (event,) = events.all()
    assert event.payload["restaurant_id"] == restaurant.id


# Checks that restaurants of two sessions are separate.
async def test_restaurant_cannot_change_foreign_orders(settings: Settings) -> None:
    """The restaurant of another session is refused."""
    async with (
        open_demo_app(settings) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        customer, restaurant = await start_demo(browser)
        _, stranger = await start_demo(other)
        placed = await place_order(browser, customer, order_body(restaurant))
        order_id = placed.json()["id"]
        await pay(browser, customer, order_id)

        status, _ = await change_status(other, stranger, order_id, "ACCEPTED")

    assert status == 403
