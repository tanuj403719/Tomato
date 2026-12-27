"""Helpers for tests of the demonstration."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from app.core.config import Settings
from app.main import create_app
from tests.integration.conftest import DEMO_ACCESS_CODE
from tests.integration.order_api import TestActor, order_body, place_order

SESSION_PATH = "/api/demo/session"
RESTAURANTS_PATH = "/api/demo/restaurants"
DEMO_HEADER = {"X-Demo-Request": "1"}


# Starts an application whose settings differ from those of the other tests.
@asynccontextmanager
async def open_demo_app(settings: Settings, **changes: Any) -> AsyncIterator[FastAPI]:
    """Run an application while the block runs.

    Args:
        settings: Settings of the test.
        **changes: Settings to replace. They are not validated, which allows a session
            of one second.

    Yields:
        The started application.
    """
    app = create_app(settings.model_copy(update=changes))
    async with app.router.lifespan_context(app):
        yield app


# Opens a browser that has not been here before.
@asynccontextmanager
async def open_browser(
    app: FastAPI, address: str = "192.0.2.1"
) -> AsyncIterator[AsyncClient]:
    """Open a client with its own, empty collection of cookies.

    Args:
        app: The application to call.
        address: Network address of the visitor.

    Yields:
        The client.
    """
    transport = ASGITransport(app=app, client=(address, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as browser:
        yield browser


# Sends a request to start a demonstration.
async def request_demo(
    browser: AsyncClient, access_code: str = DEMO_ACCESS_CODE
) -> Response:
    """Ask for a demo session.

    Args:
        browser: The visitor's browser. It keeps the cookie.
        access_code: Code the visitor enters.
    """
    return await browser.post(
        SESSION_PATH, json={"access_code": access_code}, headers=DEMO_HEADER
    )


# Starts a demonstration that must succeed.
async def start_demo(browser: AsyncClient) -> tuple[TestActor, TestActor]:
    """Start a session.

    Args:
        browser: The visitor's browser.

    Returns:
        The first customer and the first restaurant of the session. Most tests need only
        these two.
    """
    response = await request_demo(browser)
    assert response.status_code == 201
    body = response.json()
    [customers, restaurants] = read_actors(body)
    return customers[0], restaurants[0]


# Finds the people of a session.
def read_actors(body: dict[str, Any]) -> tuple[list[TestActor], list[TestActor]]:
    """Return all customers and all restaurants of a session, sorted by name.

    Args:
        body: Description of the session, as the website gets it.
    """
    customers, restaurants = (
        [TestActor(id=actor["id"], token=actor["token"]) for actor in body[kind]]
        for kind in ("customers", "restaurants")
    )
    return customers, restaurants


# Sends a request to pay for an order.
async def pay(
    browser: AsyncClient, customer: TestActor, order_id: str, **options: Any
) -> Response:
    """Simulate a payment.

    Args:
        browser: The visitor's browser.
        customer: Actor whose token is sent.
        order_id: Order to pay for.
        **options: Further options of the request.
    """
    return await browser.post(
        f"/api/demo/orders/{order_id}/payment",
        headers=customer.headers | DEMO_HEADER,
        **options,
    )


# Places an order that must succeed.
async def order(
    browser: AsyncClient, customer: TestActor, restaurant: TestActor, **changes: Any
) -> dict[str, Any]:
    """Place an order and return it.

    Args:
        browser: The visitor's browser.
        customer: Customer who orders.
        restaurant: Restaurant that receives the order.
        **changes: Values that replace the defaults of the order.
    """
    response = await place_order(browser, customer, order_body(restaurant, **changes))
    assert response.status_code == 201
    return response.json()
