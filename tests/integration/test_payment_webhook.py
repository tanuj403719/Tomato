"""Tests of POST /api/payments/webhook with real requests and a database."""

import asyncio
import json
import logging
import time
import uuid
from collections import Counter
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models import Order, OrderStatusHistory, OutboxEvent, PaymentEvent
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.payments import PaymentRepository
from tests.helpers import sign_webhook
from tests.integration.conftest import WEBHOOK_SECRET
from tests.integration.factories import make_order

pytestmark = pytest.mark.integration

WEBHOOK_PATH = "/api/payments/webhook"


# Saves an unpaid order for 500.00.
@pytest.fixture
async def order(engine: AsyncEngine) -> Order:
    """Return an order that is visible to the application.

    Args:
        engine: Engine connected to the test database.
    """
    return await save_order(engine)


# Saves an order so that other connections can see it.
async def save_order(engine: AsyncEngine, **overrides: Any) -> Order:
    """Commit a new order.

    Args:
        engine: Engine connected to the test database.
        **overrides: Values that replace the defaults.

    Returns:
        The saved order.
    """
    new_order = make_order(**overrides)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        session.add(new_order)
        await session.commit()
    return new_order


# Builds the content of an event.
def make_event(order_id: uuid.UUID, amount: Any = 500, **overrides: Any) -> dict:
    """Return a payment event with a unique ID.

    Args:
        order_id: Order that was paid.
        amount: Paid amount.
        **overrides: Top-level values that replace the defaults.
    """
    event = {
        "id": f"payment_event_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        "data": {"order_id": str(order_id), "amount": amount},
    }
    return event | overrides


# Sends bytes with a signature.
async def send_raw(
    client: AsyncClient, raw_body: bytes, signature: str | None = None
) -> Response:
    """Send a webhook body exactly as given.

    Args:
        client: Client for the application.
        raw_body: Bytes to send.
        signature: Header value; a correct one is created when omitted.
    """
    headers = {
        "Content-Type": "application/json",
        "X-Signature": signature or sign_webhook(raw_body, WEBHOOK_SECRET),
    }
    return await client.post(WEBHOOK_PATH, content=raw_body, headers=headers)


# Sends an event with a correct signature.
async def send(client: AsyncClient, event: Any) -> Response:
    """Encode, sign and send an event.

    Args:
        client: Client for the application.
        event: Content to send as JSON.
    """
    return await send_raw(client, json.dumps(event).encode())


# Reads an order as another request would see it.
async def reload_order(engine: AsyncEngine, order: Order) -> Order:
    """Load the committed state of an order.

    Args:
        engine: Engine connected to the test database.
        order: Order to load.
    """
    async with AsyncSession(engine) as session:
        return await session.get_one(Order, order.id)


# Counts rows that belong to an order.
async def count_rows(engine: AsyncEngine, model: type, order: Order) -> int:
    """Count the rows of a table that refer to an order.

    Args:
        engine: Engine connected to the test database.
        model: Model with an ``order_id`` column.
        order: Order the rows refer to.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(func.count()).select_from(model).where(model.order_id == order.id)
        )


# Verifies that a rejected request had no effect.
async def assert_unpaid(engine: AsyncEngine, order: Order) -> None:
    """Check that an order is unpaid and has no payment events.

    Args:
        engine: Engine connected to the test database.
        order: Order to check.
    """
    saved = await reload_order(engine, order)
    assert saved.payment_status is PaymentStatus.PENDING
    assert saved.paid_at is None
    assert await count_rows(engine, PaymentEvent, order) == 0


# Checks the normal case, and everything it must not do.
async def test_valid_event_changes_only_payment_state(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """The order is paid, but not accepted, dispatched or given a rider."""
    event = make_event(order.id)

    response = await send(client, event)

    assert response.status_code == 200
    assert response.json() == {"status": "processed"}
    saved = await reload_order(engine, order)
    assert saved.payment_status is PaymentStatus.SUCCEEDED
    assert saved.paid_at is not None
    assert saved.current_status is OrderStatus.PLACED
    assert saved.dispatch_status is DispatchStatus.NOT_STARTED
    assert saved.rider_id is None
    assert await count_rows(engine, OutboxEvent, order) == 0
    assert await count_rows(engine, OrderStatusHistory, order) == 0

    async with AsyncSession(engine) as session:
        recorded = await session.scalar(
            select(PaymentEvent).where(PaymentEvent.order_id == order.id)
        )
    assert recorded.external_event_id == event["id"]
    assert recorded.event_type == "payment.succeeded"
    assert recorded.amount == Decimal("500.00")


# Checks that amounts are compared exactly.
@pytest.mark.parametrize("amount_text", ["499.99", "500.01", "0", "50000"])
async def test_wrong_amount_is_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Order, amount_text: str
) -> None:
    """Even a difference of 0.01 is refused."""
    response = await send(client, make_event(order.id, float(amount_text)))

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Payment amount does not match the order total"
    }
    await assert_unpaid(engine, order)


# Checks an amount that a float cannot represent.
async def test_decimal_amount_is_exact(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """99999999.99 matches, and an amount that only a float would round fails."""
    order = await save_order(engine, total_amount=Decimal("99999999.99"))
    template = json.dumps(make_event(order.id, "AMOUNT"))

    # As a float, this would be rounded to 99999999.99 and wrongly accepted.
    too_precise = template.replace('"AMOUNT"', "99999999.990000000001")
    exact = template.replace('"AMOUNT"', "99999999.99")

    assert (await send_raw(client, too_precise.encode())).status_code == 422
    assert (await send_raw(client, exact.encode())).status_code == 200


# Checks requests that do not prove where they come from.
@pytest.mark.parametrize(
    "make_signature",
    [
        pytest.param(lambda body: sign_webhook(body, "wrong-secret"), id="wrong"),
        pytest.param(
            lambda body: sign_webhook(body + b" ", WEBHOOK_SECRET), id="tampered"
        ),
        pytest.param(lambda body: "not-a-signature", id="malformed"),
        pytest.param(lambda body: "t=soon,v1=" + "a" * 64, id="bad-timestamp"),
        pytest.param(
            lambda body: sign_webhook(body, WEBHOOK_SECRET, int(time.time()) - 3600),
            id="old",
        ),
    ],
)
async def test_untrusted_requests_are_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Order, make_signature: Any
) -> None:
    """Every signature problem gives the same answer and changes nothing."""
    raw_body = json.dumps(make_event(order.id)).encode()

    response = await send_raw(client, raw_body, make_signature(raw_body))

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid webhook signature"}
    await assert_unpaid(engine, order)


# Checks a request without any signature.
async def test_missing_signature_is_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """Without X-Signature the request is refused with 401, not 422."""
    response = await client.post(WEBHOOK_PATH, json=make_event(order.id))

    assert response.status_code == 401
    await assert_unpaid(engine, order)


# Checks that the signature is examined before the content.
async def test_signature_is_checked_before_json(client: AsyncClient) -> None:
    """Invalid JSON with a bad signature gives 401 rather than 400."""
    response = await send_raw(client, b"{broken", "not-a-signature")

    assert response.status_code == 401


# Checks signed bodies that are not JSON.
@pytest.mark.parametrize(
    "raw_body",
    [
        b"",
        b"{broken",
        b"\xff\xfe\xfa",
        b'{"amount": NaN}',
        # Almost as long as a request may be.
        pytest.param(b"[" * 65_000, id="deeply-nested"),
    ],
)
async def test_invalid_json_is_rejected(client: AsyncClient, raw_body: bytes) -> None:
    """A signed body that cannot be parsed gives 400."""
    response = await send_raw(client, raw_body)

    assert response.status_code == 400
    assert response.json() == {"detail": "Request body is not valid JSON"}


# Checks signed JSON with missing or unusable fields.
@pytest.mark.parametrize(
    ("change", "field"),
    [
        (lambda event: event.pop("id"), "id"),
        (lambda event: event.pop("type"), "type"),
        (lambda event: event.pop("data"), "data"),
        (lambda event: event["data"].pop("order_id"), "order_id"),
        (lambda event: event["data"].pop("amount"), "amount"),
        (lambda event: event.update(id=""), "id"),
        (lambda event: event.update(id="line\nbreak"), "id"),
        (lambda event: event.update(id="nul\x00"), "id"),
        (lambda event: event["data"].update(order_id="not-a-uuid"), "order_id"),
        (lambda event: event["data"].update(amount=-500), "amount"),
        (lambda event: event["data"].update(amount="500"), "amount"),
        (lambda event: event["data"].update(amount=True), "amount"),
        (lambda event: event["data"].update(amount=500.001), "amount"),
        (lambda event: event["data"].update(amount=1e300), "amount"),
    ],
)
async def test_invalid_fields_are_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Order, change: Any, field: str
) -> None:
    """The response names the field but does not repeat its value."""
    event = make_event(order.id)
    change(event)

    response = await send(client, event)

    assert response.status_code == 422
    assert response.json() == {"detail": f"Invalid payment event: check {field}"}
    await assert_unpaid(engine, order)


# Checks JSON that is not an object at all.
async def test_json_that_is_not_an_object_is_rejected(client: AsyncClient) -> None:
    """A signed list is valid JSON but not an event."""
    assert (await send(client, [1, 2])).status_code == 422


# Checks an order that does not exist.
async def test_unknown_order_is_rejected(client: AsyncClient) -> None:
    """A correct event for an unknown order gives 404."""
    response = await send(client, make_event(uuid.uuid4()))

    assert response.status_code == 404
    assert response.json() == {"detail": "Order not found"}


# Checks event types that we do not use.
async def test_other_event_types_are_ignored(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """They are acknowledged, so the sender stops retrying, but not applied."""
    response = await send(client, make_event(order.id, type="payment.failed"))

    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}
    await assert_unpaid(engine, order)


# Checks an ordinary retry.
async def test_repeated_event_is_applied_once(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """A retry succeeds without a second row or a new paid_at."""
    event = make_event(order.id)
    await send(client, event)
    first_paid_at = (await reload_order(engine, order)).paid_at

    # Different spacing and 500.0 instead of 500, but the same meaning.
    event["data"]["amount"] = 500.0
    response = await send_raw(client, json.dumps(event, indent=4).encode())

    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    assert (await reload_order(engine, order)).paid_at == first_paid_at
    assert await count_rows(engine, PaymentEvent, order) == 1


# Checks an event ID that is used for something else.
async def test_event_id_with_other_content_is_rejected(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """The same ID with another amount or order gives 409."""
    other_order = await save_order(engine)
    event = make_event(order.id)
    await send(client, event)

    changed_amount = make_event(order.id, 1, id=event["id"])
    changed_order = make_event(other_order.id, id=event["id"])

    for changed in (changed_amount, changed_order):
        response = await send(client, changed)
        assert response.status_code == 409
        assert response.json() == {
            "detail": "Event ID was already used with different content"
        }
    await assert_unpaid(engine, other_order)


# Checks a second payment for one order.
async def test_second_payment_keeps_original_payment_time(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """A different success event is recorded but changes nothing."""
    await send(client, make_event(order.id))
    first_paid_at = (await reload_order(engine, order)).paid_at

    response = await send(client, make_event(order.id))

    assert response.status_code == 200
    assert response.json() == {"status": "already_paid"}
    assert (await reload_order(engine, order)).paid_at == first_paid_at
    assert await count_rows(engine, PaymentEvent, order) == 2


# Checks a payment that arrives after cancellation.
async def test_cancelled_order_cannot_be_paid(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """The event is refused and leaves no trace."""
    order = await save_order(engine, current_status=OrderStatus.CANCELLED)

    response = await send(client, make_event(order.id))

    assert response.status_code == 409
    await assert_unpaid(engine, order)


# Checks one event delivered many times at once.
async def test_simultaneous_duplicates_are_applied_once(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """Ten identical requests give one 'processed' and nine 'duplicate'."""
    event = make_event(order.id)

    responses = await asyncio.gather(*(send(client, event) for _ in range(10)))

    assert {response.status_code for response in responses} == {200}
    assert Counter(response.json()["status"] for response in responses) == {
        "processed": 1,
        "duplicate": 9,
    }
    assert await count_rows(engine, PaymentEvent, order) == 1


# Checks different events for one order at once.
async def test_simultaneous_payments_do_not_deadlock(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """Ten distinct events all succeed, and exactly one pays the order."""
    responses = await asyncio.gather(
        *(send(client, make_event(order.id)) for _ in range(10))
    )

    assert Counter(response.json().get("status") for response in responses) == {
        "processed": 1,
        "already_paid": 9,
    }
    assert await count_rows(engine, PaymentEvent, order) == 10


# Checks one event ID used for two orders at once.
async def test_simultaneous_conflicts_pay_one_order(
    client: AsyncClient, engine: AsyncEngine, order: Order
) -> None:
    """Only the unique constraint can stop this, as each locks another order."""
    other_order = await save_order(engine)
    event = make_event(order.id)
    other_event = make_event(other_order.id, id=event["id"])

    responses = await asyncio.gather(send(client, event), send(client, other_event))

    assert sorted(response.status_code for response in responses) == [200, 409]
    saved = [await reload_order(engine, item) for item in (order, other_order)]
    assert [item.payment_status for item in saved].count(PaymentStatus.SUCCEEDED) == 1


# Checks that a crash halfway leaves nothing behind.
async def test_failure_rolls_back_everything(
    client: AsyncClient,
    engine: AsyncEngine,
    order: Order,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If marking the order fails, the event is not kept and a retry works."""

    # Stands in for a crash after the event was inserted.
    async def fail(*_: object) -> None:
        """Raise an error instead of updating the order.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("simulated failure")

    event = make_event(order.id)
    with monkeypatch.context() as patch:
        patch.setattr(PaymentRepository, "mark_order_paid", fail)
        with pytest.raises(RuntimeError, match="simulated failure"):
            await send(client, event)
    await assert_unpaid(engine, order)

    # If the event had been kept, this would wrongly answer "duplicate".
    assert (await send(client, event)).json() == {"status": "processed"}


# Checks that secrets stay secret.
async def test_secrets_are_not_logged_or_returned(
    client: AsyncClient, order: Order, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither the secret nor the expected signature appears anywhere."""
    raw_body = json.dumps(make_event(order.id)).encode()
    valid_header = sign_webhook(raw_body, WEBHOOK_SECRET)
    valid_signature = valid_header.split("v1=")[1]
    wrong_header = valid_header[:-64] + "0" * 64

    with caplog.at_level(logging.DEBUG):
        responses = [
            await send_raw(client, raw_body, wrong_header),
            await send_raw(client, raw_body, valid_header),
        ]

    assert [response.status_code for response in responses] == [401, 200]
    output = "".join(response.text for response in responses) + "".join(
        str(vars(record)) for record in caplog.records
    )
    assert WEBHOOK_SECRET not in output
    assert valid_signature not in output


# Checks the public documentation.
async def test_webhook_is_documented(client: AsyncClient) -> None:
    """The OpenAPI schema describes the body, header and responses."""
    schema = (await client.get("/openapi.json")).json()

    operation = schema["paths"][WEBHOOK_PATH]["post"]
    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert body["required"] == ["id", "type", "data"]
    assert body["properties"]["data"]["required"] == ["order_id", "amount"]
    assert operation["parameters"][0]["name"] == "X-Signature"
    assert operation["responses"].keys() == {"200", "400", "401", "404", "409", "422"}
