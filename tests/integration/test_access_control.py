"""Tests of one question for every address of the API: who may do this?

``ROUTES`` is the complete list. Whoever adds a route has to add a line here, and so has
to decide who may use it. Otherwise the first test fails.
"""

import asyncio
import uuid
from enum import StrEnum
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.security import ActorRole
from app.main import create_app
from tests.integration.demo import DEMO_HEADER, open_demo_app, pay
from tests.integration.operations import open_visitor, run_workers
from tests.integration.order_api import (
    ORDERS_PATH,
    TestActor,
    create_actors,
    make_actor,
    order_body,
    place_order,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]


# Names what somebody needs to use an address.
class Access(StrEnum):
    """The ways to prove who you are, or that you may do something."""

    # Nothing private is shown, or the body must contain the code of the operators.
    OPEN = "nothing"
    SIGNATURE = "the signature of the payment provider"
    ACTOR = "the token of any role"
    CUSTOMER = "the token of a customer"
    RIDER = "the token of a rider"
    DEMO = "the cookie of a demonstration"
    OPERATOR = "the cookie of an operator"


ROUTES: dict[tuple[str, str], Access] = {
    ("GET", "/"): Access.OPEN,
    ("GET", "/health"): Access.OPEN,
    ("GET", "/health/live"): Access.OPEN,
    ("GET", "/docs"): Access.OPEN,
    ("GET", "/redoc"): Access.OPEN,
    ("GET", "/openapi.json"): Access.OPEN,
    # Exists only if somebody switches it on, and never in production.
    ("POST", "/api/eval/actors"): Access.OPEN,
    ("POST", "/api/payments/webhook"): Access.SIGNATURE,
    ("POST", "/api/orders"): Access.CUSTOMER,
    ("GET", "/api/orders"): Access.ACTOR,
    ("GET", "/api/orders/{order_id}"): Access.ACTOR,
    ("POST", "/api/orders/{order_id}/status"): Access.ACTOR,
    ("POST", "/api/orders/{order_id}/reject"): Access.ACTOR,
    ("GET", "/api/orders/{order_id}/track"): Access.CUSTOMER,
    ("GET", "/api/riders/{rider_id}"): Access.RIDER,
    ("POST", "/api/riders/{rider_id}/location"): Access.RIDER,
    ("GET", "/api/riders/{rider_id}/offers"): Access.RIDER,
    ("POST", "/api/riders/{rider_id}/offers/{offer_id}/accept"): Access.RIDER,
    # Everybody may start a demo of their own, within the limits. Reading without a
    # cookie answers "no session".
    ("POST", "/api/demo/session"): Access.OPEN,
    ("GET", "/api/demo/session"): Access.OPEN,
    ("DELETE", "/api/demo/session"): Access.OPEN,
    ("GET", "/api/demo/restaurants"): Access.DEMO,
    ("POST", "/api/demo/orders/{order_id}/payment"): Access.DEMO,
    ("GET", "/api/demo/operations/overview"): Access.DEMO,
    ("GET", "/api/demo/operations/riders"): Access.DEMO,
    ("GET", "/api/demo/operations/orders"): Access.DEMO,
    ("GET", "/api/demo/operations/orders/{order_id}"): Access.DEMO,
    ("GET", "/api/demo/operations/activity"): Access.DEMO,
    ("GET", "/api/demo/operations/metrics"): Access.DEMO,
    ("GET", "/api/demo/operations/workers"): Access.DEMO,
    ("POST", "/api/operations/session"): Access.OPEN,
    ("DELETE", "/api/operations/session"): Access.OPEN,
    ("GET", "/api/operations/system"): Access.OPERATOR,
}
_BODIES: dict[str, dict[str, Any]] = {
    "/api/orders/{order_id}/status": {"status": "ACCEPTED"},
    "/api/orders/{order_id}/reject": {"reason": "KITCHEN_TOO_BUSY"},
    "/api/riders/{rider_id}/location": {"lat": 28.61, "lng": 77.03},
}
_ROLES = {Access.CUSTOMER: ActorRole.CUSTOMER, Access.RIDER: ActorRole.RIDER}


# Selects routes for a test.
def _routes_with(*kinds: Access) -> list[tuple[str, str]]:
    """Return the routes that need one of these proofs.

    Args:
        *kinds: What the routes need.
    """
    return [route for route, access in ROUTES.items() if access in kinds]


# Finds out what the application really answers.
def _read_routes(app: FastAPI) -> set[tuple[str, str]]:
    """Return method and path of every route, also of those that Swagger does not show.

    Args:
        app: The application.
    """
    found = set()
    for entry in app.routes:
        # FastAPI keeps a router that was included as a single entry.
        router = getattr(entry, "original_router", None)
        for route in router.routes if router else [entry]:
            found |= {(method, route.path) for method in route.methods - {"HEAD"}}
    return found


# Sends a request that is correct, apart from the caller.
async def _call(
    client: AsyncClient, method: str, path: str, headers: dict[str, str]
) -> int:
    """Return the status of the answer.

    Args:
        client: Client for the application.
        method: HTTP method.
        path: Path with names such as ``{order_id}``. They get random values.
        headers: Whatever the caller uses as a proof.
    """
    address = path.format(
        order_id=uuid.uuid4(), rider_id=uuid.uuid4(), offer_id=uuid.uuid4()
    )
    answer = await client.request(
        method,
        address,
        json=_BODIES.get(path),
        headers={"Idempotency-Key": str(uuid.uuid4())} | DEMO_HEADER | headers,
    )
    return answer.status_code


# Checks that nobody can add a route without thinking about access.
def test_the_list_of_routes_is_complete(settings: Settings) -> None:
    """The table contains exactly the routes of an application with every mode on."""
    assert _read_routes(create_app(settings)) == set(ROUTES)


# Checks every way to get in without a valid token.
@pytest.mark.parametrize(
    ("method", "path"), _routes_with(Access.ACTOR, Access.CUSTOMER, Access.RIDER)
)
async def test_only_a_valid_token_opens_a_route(
    client: AsyncClient, method: str, path: str
) -> None:
    """Nothing, nonsense, old, foreign, unsigned and changed tokens all get 401."""
    role = _ROLES.get(ROUTES[method, path], ActorRole.CUSTOMER)
    good = make_actor(role)
    claims = jwt.decode(good.token, options={"verify_signature": False})
    start, content, signature = good.token.split(".")
    proofs = {
        "nothing": {},
        "another scheme": {"Authorization": "Basic Y3VzdG9tZXI6cGFzc3dvcmQ="},
        "nonsense": TestActor("", "nonsense").headers,
        "expired": make_actor(role, age=61).headers,
        "signed by somebody else": make_actor(role, secret="s" * 40).headers,
        "not signed": TestActor("", jwt.encode(claims, None, "none")).headers,
        "changed": TestActor("", f"{start}.{content}x.{signature}").headers,
    }

    answers = {
        name: await _call(client, method, path, headers)
        for name, headers in proofs.items()
    }

    assert answers == dict.fromkeys(proofs, 401)


# Checks that a valid token is not enough.
@pytest.mark.parametrize(
    ("method", "path"), _routes_with(Access.CUSTOMER, Access.RIDER)
)
async def test_other_roles_are_refused(
    client: AsyncClient, method: str, path: str
) -> None:
    """Each role gets 403 for what only another role may do."""
    others = set(ActorRole) - {_ROLES[ROUTES[method, path]]}

    answers = {
        role: await _call(client, method, path, make_actor(role).headers)
        for role in others
    }

    assert answers == dict.fromkeys(others, 403)


# Checks what only visitors and operators may see.
@pytest.mark.parametrize(("method", "path"), _routes_with(Access.DEMO, Access.OPERATOR))
async def test_tokens_and_invented_cookies_do_not_replace_a_session(
    client: AsyncClient, method: str, path: str
) -> None:
    """Without the right cookie, the answer is 401, whatever else is sent."""
    customer = make_actor().headers
    invented = "; ".join(
        f"{name}={value}"
        for name in ("tomato_demo_session", "tomato_operator")
        for value in (uuid.uuid4(), make_actor().token)
    )

    answers = [
        await _call(client, method, path, headers)
        for headers in ({}, customer, {"Cookie": invented} | customer)
    ]

    assert answers == [401, 401, 401]


# Checks the protection against other websites.
@pytest.mark.parametrize(
    ("method", "path"),
    [
        (method, path)
        for method, path in ROUTES
        if method != "GET" and path.startswith(("/api/demo/", "/api/operations/"))
    ],
)
async def test_changes_with_a_cookie_need_our_header(
    client: AsyncClient, method: str, path: str
) -> None:
    """Browsers send cookies by themselves, but this header only for our own website."""
    answer = await client.request(
        method, path.format(order_id=uuid.uuid4()), headers=make_actor().headers
    )

    assert answer.status_code == 403


# Checks the ownership of every order and rider.
async def test_the_right_role_is_not_enough(
    settings: Settings, engine: AsyncEngine, redis: Redis, client: AsyncClient
) -> None:
    """People of another demo and of ordinary traffic reach nothing, and change nothing.

    They use valid tokens and cookies of their own, and know every ID.
    """
    async with (
        open_demo_app(settings) as app,
        open_visitor(app) as owner,
        open_visitor(app, "192.0.2.2") as other,
    ):
        order_id = await owner.make_ready()
        await owner.go_online(0)
        await run_workers(engine, redis, settings)
        rider, second_rider = owner.riders[:2]
        before = await owner.look(f"orders/{order_id}")
        [offer] = before["offers"]
        riders_before = await owner.look("riders")

        [customer] = await create_actors(client, "customers")
        [restaurant] = await create_actors(client, "restaurants")
        [ordinary_rider] = await create_actors(client, "riders")
        customers = [other.customer, customer]
        riders = [second_rider, *other.riders, ordinary_rider]
        everybody = [*customers, other.restaurant, restaurant, *riders]

        refused = []
        # Orders of others.
        for actor in everybody:
            path = f"{ORDERS_PATH}/{order_id}"
            refused.append(await client.get(path, headers=actor.headers))
            refused += [
                await client.post(
                    f"{path}/status", json={"status": status}, headers=actor.headers
                )
                for status in ("ACCEPTED", "READY", "PICKED_UP", "DELIVERED")
            ]
            # A stream that opens by mistake would never end.
            async with asyncio.timeout(5):
                refused.append(await client.get(f"{path}/track", headers=actor.headers))
            listed = await client.get(ORDERS_PATH, headers=actor.headers)
            assert listed.json()["orders"] == []
        # Riders of others, and their offers.
        for actor in riders:
            path = f"/api/riders/{rider.id}"
            refused.append(await client.get(path, headers=actor.headers))
            refused.append(await client.get(f"{path}/offers", headers=actor.headers))
            refused.append(
                await client.post(
                    f"{path}/location",
                    json={"lat": 28.7, "lng": 77.1},
                    headers=actor.headers,
                )
            )
            # Once in the name of the owner, once in their own name.
            for name in (rider.id, actor.id):
                refused.append(
                    await client.post(
                        f"/api/riders/{name}/offers/{offer['id']}/accept",
                        headers=actor.headers,
                    )
                )
        # What needs a cookie: with the one of the other demonstration.
        refused.append(await pay(other.browser, other.customer, order_id))
        refused.append(await pay(other.browser, owner.customer, order_id))
        refused.append(await other.request(f"orders/{order_id}"))
        assert (await other.look("orders"))["orders"] == []
        assert (await other.look("activity", order_id=order_id))["entries"] == []
        # A restaurant that belongs to somebody else's demonstration.
        for actor in customers:
            refused.append(
                await place_order(client, actor, order_body(owner.restaurant))
            )

        assert {answer.status_code for answer in refused} <= {403, 404}, [
            (str(answer.request.url), answer.status_code) for answer in refused
        ]
        assert await owner.look(f"orders/{order_id}") == before
        assert _positions(await owner.look("riders")) == _positions(riders_before)
        # The offer still works for the rider who received it.
        await owner.accept(0, order_id)


# Leaves out what changes with every second.
def _positions(fleet: dict[str, Any]) -> list[Any]:
    """Return who is where, and with how many orders.

    Args:
        fleet: Answer of ``GET /api/demo/operations/riders``.
    """
    return [
        (rider["id"], rider["location"], rider["active_orders"])
        for rider in fleet["riders"]
    ]
