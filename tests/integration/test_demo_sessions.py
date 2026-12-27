"""Tests of starting, using and ending demo sessions."""

import asyncio
import logging
import uuid

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.security import ActorRole, verify_access_token
from app.dependencies.demo import SESSION_COOKIE
from app.models import Customer, DemoSessionRecord, Restaurant, Rider
from app.repositories.attempts import AttemptRepository
from app.schemas.common import Location
from app.services import demo_sessions
from tests.helpers import distance_km
from tests.integration.conftest import DEMO_ACCESS_CODE, JWT_SECRET
from tests.integration.demo import (
    DEMO_HEADER,
    RESTAURANTS_PATH,
    SESSION_PATH,
    open_browser,
    open_demo_app,
    request_demo,
    start_demo,
)
from tests.integration.order_api import count_all, order_body, place_order

pytestmark = pytest.mark.integration


# Checks that the endpoints do not exist unless they are wanted.
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", SESSION_PATH),
        ("GET", SESSION_PATH),
        ("DELETE", SESSION_PATH),
        ("GET", RESTAURANTS_PATH),
        ("POST", "/api/demo/orders/3fa85f64-5717-4562-b3fc-2c963f66afa6/payment"),
    ],
)
async def test_disabled_demo_mode_has_no_endpoints(
    settings: Settings, method: str, path: str
) -> None:
    """With the mode switched off, every address answers 404."""
    async with (
        open_demo_app(settings, demo_mode_enabled=False) as app,
        open_browser(app) as browser,
    ):
        response = await browser.request(method, path, headers=DEMO_HEADER)

    assert response.status_code == 404


# Checks what a new session consists of.
async def test_start_creates_the_actors(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """A session has three customers, three restaurants and three riders."""
    response = await request_demo(client)

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    names = {
        kind: [actor["name"] for actor in body[kind]]
        for kind in ("customers", "restaurants", "riders")
    }
    assert names == {
        "customers": ["Demo Customer 1", "Demo Customer 2", "Demo Customer 3"],
        "restaurants": [
            "Delhi Spice Kitchen",
            "The Burger Junction",
            "Urban Pizza House",
        ],
        "riders": ["Demo Rider 1", "Demo Rider 2", "Demo Rider 3"],
    }
    assert 7190 <= body["expires_in_seconds"] <= 7200
    assert body["tokens_expire_in_seconds"] == 900
    async with AsyncSession(engine) as session:
        customers, restaurants, riders = [
            [await session.get_one(model, actor["id"]) for actor in body[kind]]
            for kind, model in (
                ("customers", Customer),
                ("restaurants", Restaurant),
                ("riders", Rider),
            )
        ]
        record = await session.get_one(DemoSessionRecord, body["id"])
    center = Location(**body["location"])
    # Everybody can reach everybody: a rider is found within 3 km of a restaurant.
    for restaurant in restaurants:
        place = Location(lat=restaurant.latitude, lng=restaurant.longitude)
        assert distance_km(center, place) == pytest.approx(1.0, abs=0.01)
    for customer, described in zip(customers, body["customers"], strict=True):
        home = Location(lat=customer.home_latitude, lng=customer.home_longitude)
        assert distance_km(center, home) == pytest.approx(1.8, abs=0.01)
        assert described["address"] == customer.home_address
        assert described["location"] == home.model_dump()
    assert [rider.capacity for rider in riders] == [3, 3, 3]
    # All of them belong to the lasting record of this session.
    assert record.ended_at is None
    assert {actor.demo_session_id for actor in (*customers, *restaurants, *riders)} == {
        record.id
    }


# Checks that each token stands for the right actor.
async def test_tokens_belong_to_their_actors(client: AsyncClient) -> None:
    """Each has the right role and the ID of the session. No two are the same."""
    body = (await request_demo(client)).json()
    issued = [
        *((customer, ActorRole.CUSTOMER) for customer in body["customers"]),
        *((restaurant, ActorRole.RESTAURANT) for restaurant in body["restaurants"]),
        *((rider, ActorRole.RIDER) for rider in body["riders"]),
    ]

    for described, role in issued:
        actor = verify_access_token(described["token"], SecretStr(JWT_SECRET)).actor
        assert (str(actor.id), actor.role) == (described["id"], role)
        assert str(actor.demo_session_id) == body["id"]
    assert len({described["token"] for described, _ in issued}) == 9


# Checks how the browser has to treat the cookie.
async def test_cookie_is_protected(settings: Settings) -> None:
    """The cookie is invisible for JavaScript and for other websites."""
    async with (
        open_demo_app(settings, demo_cookie_secure=True) as app,
        open_browser(app) as browser,
    ):
        response = await request_demo(browser)

    value, *attributes = response.headers["set-cookie"].split("; ")
    name, _, secret = value.partition("=")
    assert name == SESSION_COOKIE
    assert len(secret) == 43
    assert {"HttpOnly", "Secure", "SameSite=strict", "Path=/api/demo"} <= set(
        attributes
    )
    # The page must not be able to read what the cookie hides.
    assert secret not in response.text


# Checks that nobody finds a usable secret in Redis or in the logs.
async def test_secrets_are_not_stored_or_logged(
    client: AsyncClient,
    redis: Redis,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neither the cookie, the code nor a token appears anywhere."""
    with caplog.at_level(logging.DEBUG):
        body = (await request_demo(client)).json()
        await client.get(SESSION_PATH)
        await client.delete(SESSION_PATH, headers=DEMO_HEADER)
        response = await request_demo(client)
    secret = response.cookies[SESSION_COOKIE]

    hidden = [secret, DEMO_ACCESS_CODE, body["customers"][0]["token"]]
    logged = " ".join(str(record.__dict__) for record in caplog.records)
    stored = []
    async for key in redis.scan_iter(match=f"{settings.redis_key_prefix}:demo:*"):
        stored.append(key)
        # The list of active sessions is a sorted set, everything else is text.
        if key.endswith(":active"):
            stored += await redis.zrange(key, 0, -1)
        else:
            stored.append(await redis.get(key))
    assert len(stored) >= 4
    for text in hidden:
        assert text not in logged
        assert text not in " ".join(stored)


# Checks that a wrong code creates nothing.
@pytest.mark.parametrize(
    "access_code", ["", "wrong", DEMO_ACCESS_CODE + "x", DEMO_ACCESS_CODE[:-1], "ä€"]
)
async def test_wrong_code_is_refused(
    client: AsyncClient, engine: AsyncEngine, access_code: str
) -> None:
    """The answer is 403, without a cookie and without new actors."""
    before = await count_all(engine, Customer)

    response = await request_demo(client, access_code)

    assert response.status_code == 403
    assert response.json() == {"detail": "The access code is not correct"}
    assert "set-cookie" not in response.headers
    assert await count_all(engine, Customer) == before


# Checks that a rejected code is not repeated to the caller.
async def test_invalid_body_does_not_repeat_the_code(client: AsyncClient) -> None:
    """A code that is too long is refused without being shown."""
    response = await request_demo(client, "secret" * 50)

    assert response.status_code == 422
    assert "secretsecret" not in response.text


# Checks that clicking again does not fill the database.
async def test_repeated_start_keeps_the_session(
    client: AsyncClient, engine: AsyncEngine
) -> None:
    """A visitor with a session gets the same one, even without the code."""
    first = (await request_demo(client)).json()
    before = await count_all(engine, Rider)

    again = await request_demo(client, "does not matter now")

    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert [actor["id"] for actor in again.json()["customers"]] == [
        actor["id"] for actor in first["customers"]
    ]
    assert await count_all(engine, Rider) == before


# Checks that the website can continue after a reload.
async def test_session_is_found_by_its_cookie(client: AsyncClient) -> None:
    """Reading the session returns the same actors with working tokens."""
    started = (await request_demo(client)).json()

    response = await client.get(SESSION_PATH)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    session = response.json()["session"]
    assert session["id"] == started["id"]
    # Also in the same sequence, so that "restaurant 2" stays the same one.
    for kind in ("customers", "restaurants", "riders"):
        assert [(actor["id"], actor["name"]) for actor in session[kind]] == [
            (actor["id"], actor["name"]) for actor in started[kind]
        ]


# Checks that only the cookie gives access.
@pytest.mark.parametrize("cookie", [None, "", "guess", "x" * 5000])
async def test_unknown_visitor_has_no_session(
    client: AsyncClient, cookie: str | None
) -> None:
    """Without the right cookie, there is no session and nothing to see."""
    headers = {} if cookie is None else {"Cookie": f"{SESSION_COOKIE}={cookie}"}

    session = await client.get(SESSION_PATH, headers=headers)
    restaurants = await client.get(RESTAURANTS_PATH, headers=headers)

    assert (session.status_code, session.json()) == (200, {"session": None})
    assert restaurants.status_code == 401
    # Cookies are not a bearer token, so none is asked for.
    assert "www-authenticate" not in restaurants.headers


# Checks that the ID that is shown cannot be used as a key.
async def test_session_id_grants_nothing(client: AsyncClient) -> None:
    """The public ID of a session is not accepted in place of its secret."""
    started = (await request_demo(client)).json()
    client.cookies.clear()

    response = await client.get(
        SESSION_PATH, headers={"Cookie": f"{SESSION_COOKIE}={started['id']}"}
    )

    assert response.json() == {"session": None}


# Checks the protection against requests from other websites.
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_changes_need_our_header(client: AsyncClient, method: str) -> None:
    """The cookie alone cannot start or end a session."""
    await start_demo(client)

    response = await client.request(
        method, SESSION_PATH, json={"access_code": DEMO_ACCESS_CODE}
    )

    assert response.status_code == 403
    assert (await client.get(SESSION_PATH)).json()["session"] is not None


# Checks that the browser is not told to trust other websites.
async def test_other_websites_get_no_permission(client: AsyncClient) -> None:
    """A browser that asks for permission on behalf of another website gets none."""
    response = await client.options(
        SESSION_PATH,
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-demo-request",
        },
    )

    assert response.status_code == 405
    assert not [name for name in response.headers if name.startswith("access-control")]


# Checks that a session does not last forever.
async def test_session_expires(settings: Settings) -> None:
    """After its lifetime, the session is gone and its place is free again."""
    async with (
        open_demo_app(
            settings, demo_session_lifetime_seconds=2, demo_max_active_sessions=1
        ) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        response = await request_demo(browser)
        # A token must not outlive its session either.
        assert response.json()["tokens_expire_in_seconds"] <= 2
        cookie = {"Cookie": f"{SESSION_COOKIE}={response.cookies[SESSION_COOKIE]}"}
        assert (await request_demo(other)).status_code == 503

        await asyncio.sleep(2.1)

        # Sent by hand, because the browser would have deleted the cookie itself.
        assert (await browser.get(RESTAURANTS_PATH, headers=cookie)).status_code == 401
        assert (await request_demo(other)).status_code == 201


# Checks that guessing the code is hopeless.
async def test_attempts_are_limited_per_address(settings: Settings) -> None:
    """After too many attempts, even the right code is refused for a while."""
    async with (
        open_demo_app(settings, demo_max_attempts=2) as app,
        open_browser(app) as browser,
        open_browser(app, address="192.0.2.2") as other,
    ):
        for _ in range(2):
            assert (await request_demo(browser, "wrong")).status_code == 403

        blocked = await request_demo(browser)

        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["retry-after"]) <= 600
        # Somebody else is not affected.
        assert (await request_demo(other)).status_code == 201


# Checks that a room full of people can come in.
async def test_right_codes_do_not_count_as_attempts(settings: Settings) -> None:
    """Many visitors behind one address: only wrong codes bring them to the limit."""
    async with open_demo_app(settings, demo_max_attempts=2) as app:
        # Plays one more person in the same room.
        async def visit(access_code: str) -> int:
            """Return the status of an attempt to start.

            Args:
                access_code: Code that this person enters.
            """
            async with open_browser(app) as browser:
                return (await request_demo(browser, access_code)).status_code

        right, wrong = DEMO_ACCESS_CODE, "wrong"
        assert [await visit(right) for _ in range(4)] == [201] * 4

        # The right code in between forgives itself, but not the wrong ones.
        answers = [await visit(code) for code in (wrong, right, wrong, right)]
        assert answers == [403, 201, 403, 429]


# Checks what happens if a counter ends at the wrong moment.
async def test_forgiving_never_creates_a_counter(redis: Redis) -> None:
    """A counter that has just ended does not come back as one without an end."""
    name = f"tomato-test-{uuid.uuid4().hex}:attempts"
    attempts = AttemptRepository(redis, name)

    await attempts.forgive("192.0.2.1")
    assert [key async for key in redis.scan_iter(f"{name}*")] == []

    assert (await attempts.count("192.0.2.1", 60))[0] == 1
    await attempts.forgive("192.0.2.1")
    count, wait = await attempts.count("192.0.2.1", 60)
    assert count == 1
    assert 0 < wait <= 60
    await redis.delete(*[key async for key in redis.scan_iter(f"{name}*")])


# Checks that a crowd cannot get more places than there are.
async def test_active_sessions_are_limited(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Of eight simultaneous visitors, exactly three get a session."""
    before = await count_all(engine, Restaurant)
    async with open_demo_app(settings, demo_max_active_sessions=3) as app:
        # Plays one visitor.
        async def visit(number: int) -> int:
            """Return the status of an attempt to start.

            Args:
                number: Gives each visitor a different address.
            """
            async with open_browser(app, address=f"192.0.2.{number}") as browser:
                return (await request_demo(browser)).status_code

        statuses = await asyncio.gather(*(visit(number) for number in range(8)))

    assert sorted(statuses) == [201] * 3 + [503] * 5
    # Three sessions with three restaurants each.
    assert await count_all(engine, Restaurant) == before + 9


# Checks that ending and starting again cannot fill the database.
async def test_new_sessions_are_limited_per_hour(
    settings: Settings, engine: AsyncEngine
) -> None:
    """Ended sessions still count towards the hourly limit."""
    before = await count_all(engine, Restaurant)
    async with (
        open_demo_app(settings, demo_max_new_sessions_per_hour=2) as app,
        open_browser(app) as browser,
    ):
        for _ in range(2):
            await start_demo(browser)
            await browser.delete(SESSION_PATH, headers=DEMO_HEADER)

        response = await request_demo(browser)

    assert response.status_code == 429
    assert 1 <= int(response.headers["retry-after"]) <= 3600
    assert await count_all(engine, Restaurant) == before + 6


# Checks that ending works at once, and that repeating it is harmless.
async def test_end_forgets_the_session(client: AsyncClient) -> None:
    """The cookie is deleted, and a copy of it is worthless."""
    secret = (await request_demo(client)).cookies[SESSION_COOKIE]

    first = await client.delete(SESSION_PATH, headers=DEMO_HEADER)
    second = await client.delete(SESSION_PATH, headers=DEMO_HEADER)

    assert (first.status_code, second.status_code) == (204, 204)
    assert SESSION_COOKIE not in client.cookies
    copied = await client.get(
        SESSION_PATH, headers={"Cookie": f"{SESSION_COOKIE}={secret}"}
    )
    assert copied.json() == {"session": None}


# Checks that a new session is really new.
async def test_new_session_has_new_actors(client: AsyncClient) -> None:
    """After ending a session, the next one does not see the old orders."""
    customer, restaurant = await start_demo(client)
    await place_order(client, customer, order_body(restaurant))
    await client.delete(SESSION_PATH, headers=DEMO_HEADER)

    new_customer, new_restaurant = await start_demo(client)

    assert customer.id != new_customer.id
    assert restaurant.id != new_restaurant.id
    response = await client.get("/api/orders", headers=new_customer.headers)
    assert response.json() == {"orders": [], "next_cursor": None}


# Checks that a failure does not block a place.
async def test_failed_start_frees_the_place(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the actors cannot be created, the next visitor can still start."""

    # Stands in for a database that is not reachable.
    def fail(*_: object) -> None:
        """Raise the error of an unreachable server."""
        raise ConnectionRefusedError

    async with (
        open_demo_app(settings, demo_max_active_sessions=1) as app,
        open_browser(app) as browser,
    ):
        with monkeypatch.context() as patch:
            patch.setattr(demo_sessions, "create_demo_actors", fail)
            failed = await request_demo(browser)

        assert failed.status_code == 503
        assert "set-cookie" not in failed.headers
        assert (await request_demo(browser)).status_code == 201


# Checks that a visitor sees only their own restaurants.
async def test_restaurants_are_those_of_the_session(settings: Settings) -> None:
    """The list has the three restaurants, with public details only."""
    async with (
        open_demo_app(settings) as app,
        open_browser(app) as browser,
        open_browser(app) as other,
    ):
        mine = (await request_demo(browser)).json()
        await start_demo(other)

        response = await browser.get(RESTAURANTS_PATH)

    assert response.status_code == 200
    found = response.json()["restaurants"]
    assert {item["id"] for item in found} == {
        restaurant["id"] for restaurant in mine["restaurants"]
    }
    for item in found:
        assert set(item) == {"id", "name", "address", "latitude", "longitude"}
