"""Tests of the operators' access to the queues of the whole system."""

import logging
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.security import ActorRole
from app.dependencies.operations import OPERATOR_COOKIE
from app.main import create_app
from tests.integration.conftest import DEMO_ACCESS_CODE, OPERATOR_CODE
from tests.integration.demo import (
    DEMO_HEADER,
    open_browser,
    open_demo_app,
    request_demo,
)
from tests.integration.network import open_proxy
from tests.integration.operations import (
    DEMO_OPERATIONS_PATH,
    VIEWS,
    open_visitor,
    run_workers,
)
from tests.integration.order_api import make_actor
from tests.integration.workers import through_proxy

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]

SESSION_PATH = "/api/operations/session"
SYSTEM_PATH = "/api/operations/system"


# Sends a request to sign in.
async def sign_in(browser: AsyncClient, access_code: str = OPERATOR_CODE) -> Response:
    """Send the operator code.

    Args:
        browser: Client that keeps the cookie.
        access_code: Code to try.
    """
    return await browser.post(
        SESSION_PATH, json={"access_code": access_code}, headers=DEMO_HEADER
    )


# --- Access ---


# Checks that the endpoints do not exist by default.
def test_operator_access_is_off_by_default() -> None:
    """Somebody who does not ask for it does not get it."""
    assert Settings.model_fields["operations_mode_enabled"].default is False


# Checks the application without operators.
async def test_disabled_operator_access_has_no_endpoints(settings: Settings) -> None:
    """Every address answers 404, and the demonstration works without operators."""
    async with (
        open_demo_app(settings, operations_mode_enabled=False) as app,
        open_visitor(app) as visitor,
    ):
        browser = visitor.browser
        assert (await sign_in(browser)).status_code == 404
        assert (await browser.get(SYSTEM_PATH)).status_code == 404
        deleted = await browser.delete(SESSION_PATH, headers=DEMO_HEADER)
        assert deleted.status_code == 404

        for view in VIEWS:
            await visitor.look(view)


# Checks a successful sign-in.
async def test_sign_in_sets_a_protected_cookie(settings: Settings) -> None:
    """The proof is only in a cookie that scripts and other websites cannot use."""
    async with (
        open_demo_app(settings, operations_cookie_secure=True) as app,
        open_browser(app) as browser,
    ):
        response = await sign_in(browser)

    assert response.status_code == 200
    assert response.json() == {"expires_in_seconds": 1800}
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith(f"{OPERATOR_COOKIE}=")
    for attribute in (
        "httponly",
        "secure",
        "samesite=strict",
        "path=/api/operations",
        "max-age=1800",
    ):
        assert attribute in cookie


# Checks everything that must not open the door.
async def test_nothing_of_the_demonstration_opens_the_system(
    client: AsyncClient,
) -> None:
    """Neither a visitor's cookie and code, nor the token of any role, is enough."""
    assert (await client.get(SYSTEM_PATH)).status_code == 401
    demo = (await request_demo(client)).json()
    assert (await client.get(SYSTEM_PATH)).status_code == 401
    assert (await sign_in(client, DEMO_ACCESS_CODE)).status_code == 403

    tokens = [
        actor["token"]
        for kind in ("customers", "restaurants", "riders")
        for actor in demo[kind]
    ]
    tokens += [make_actor(role).token for role in ActorRole]
    for token in tokens:
        for headers in (
            {"Authorization": f"Bearer {token}"},
            {"Cookie": f"{OPERATOR_COOKIE}={token}"},
        ):
            answer = await client.get(SYSTEM_PATH, headers=headers)
            assert answer.status_code == 401


# Checks the other direction.
async def test_operators_have_no_demonstration(client: AsyncClient) -> None:
    """The cookie of an operator is no demo session."""
    assert (await sign_in(client)).status_code == 200

    answer = await client.get(f"{DEMO_OPERATIONS_PATH}/overview")

    assert answer.status_code == 401


# Checks protection against other websites.
@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_changes_need_our_header(client: AsyncClient, method: str) -> None:
    """A form on another website cannot add the header."""
    response = await client.request(
        method, SESSION_PATH, json={"access_code": OPERATOR_CODE}
    )

    assert response.status_code == 403
    assert "set-cookie" not in response.headers


# Checks the limit for guessing.
async def test_attempts_are_limited(settings: Settings) -> None:
    """After too many attempts, even the right code is refused for a while."""
    async with (
        open_demo_app(settings, operations_max_attempts=2) as app,
        open_browser(app, "192.0.2.1") as browser,
        open_browser(app, "192.0.2.2") as other,
    ):
        assert (await sign_in(browser, "wrong")).status_code == 403
        assert (await sign_in(browser, "wrong")).status_code == 403
        blocked = await sign_in(browser)
        assert blocked.status_code == 429
        assert 0 < int(blocked.headers["retry-after"]) <= 600

        # The limits of both codes are separate, and so are the addresses.
        assert (await request_demo(browser)).status_code == 201
        assert (await sign_in(other)).status_code == 200


# Checks that only guessing is limited.
async def test_right_codes_do_not_count_as_attempts(settings: Settings) -> None:
    """An operator who signs in on several devices is not locked out."""
    async with (
        open_demo_app(settings, operations_max_attempts=1) as app,
        open_browser(app) as browser,
    ):
        for _ in range(3):
            assert (await sign_in(browser)).status_code == 200
        assert (await sign_in(browser, "wrong")).status_code == 403
        assert (await sign_in(browser)).status_code == 429


# Checks that the code does not leak.
async def test_codes_are_not_repeated_or_logged(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither answers nor logs contain what was entered."""
    with caplog.at_level(logging.DEBUG):
        wrong = await sign_in(client, "a-wrong-operator-code")
        right = await sign_in(client)
        invalid = await client.post(
            SESSION_PATH, json={"access_code": "x" * 201}, headers=DEMO_HEADER
        )

    assert invalid.status_code == 422
    log = " ".join(str(vars(record)) for record in caplog.records)
    for secret in ("a-wrong-operator-code", OPERATOR_CODE, "x" * 201):
        assert secret not in wrong.text + right.text + invalid.text
        assert secret not in log


# Checks all ways in which the access ends.
async def test_access_ends(settings: Settings) -> None:
    """It ends by signing out, with time, and when the code is changed."""
    async with open_demo_app(settings) as app, open_browser(app) as browser:
        await sign_in(browser)
        assert (await browser.get(SYSTEM_PATH)).status_code == 200
        cookie = browser.cookies[OPERATOR_COOKIE]

        await browser.delete(SESSION_PATH, headers=DEMO_HEADER)
        assert (await browser.get(SYSTEM_PATH)).status_code == 401

    headers = {"Cookie": f"{OPERATOR_COOKIE}={cookie}"}
    changed = SecretStr("another-long-operator-code")
    async with (
        open_demo_app(settings, operations_access_code=changed) as app,
        open_browser(app) as browser,
    ):
        assert (await browser.get(SYSTEM_PATH, headers=headers)).status_code == 401

    async with (
        open_demo_app(settings, operations_session_lifetime_seconds=-1) as app,
        open_browser(app) as browser,
    ):
        expired = await sign_in(browser)
        token = expired.headers["set-cookie"].split("=", 1)[1].split(";")[0]
        answer = await browser.get(
            SYSTEM_PATH, headers={"Cookie": f"{OPERATOR_COOKIE}={token}"}
        )
        assert answer.status_code == 401


# --- Content ---


# Checks that operators see everybody together.
async def test_operators_see_the_queues_of_everybody(
    settings: Settings, engine: AsyncEngine, redis: Redis
) -> None:
    """Two demonstrations are waiting. The visitor sees one, the operator both."""
    fresh = settings.model_copy(update={"system_metrics_max_age_seconds": 0})
    async with (
        open_demo_app(fresh) as app,
        open_visitor(app, "192.0.2.1") as first,
        open_visitor(app, "192.0.2.2") as second,
        open_browser(app, "192.0.2.3") as operator,
    ):
        await sign_in(operator)
        await first.make_ready()
        await second.make_ready()

        waiting = (await operator.get(SYSTEM_PATH)).json()
        assert (waiting["outbox"]["waiting"], waiting["outbox"]["due"]) == (2, 2)
        assert waiting["outbox"]["oldest_age_seconds"] >= 0
        assert waiting["stream"] == {
            "entries": 0,
            "undelivered": 0,
            "unconfirmed": 0,
        }
        assert (await first.look("overview"))["pipeline"]["events_waiting"] == 1

        await run_workers(engine, redis, settings)
        searching = (await operator.get(SYSTEM_PATH)).json()
        assert searching["outbox"]["waiting"] == 0
        assert searching["outbox"]["oldest_age_seconds"] is None
        assert searching["jobs"]["unfinished"] == 2
        # Finished messages stay in the stream, so its length is no backlog.
        assert searching["stream"] == {
            "entries": 2,
            "undelivered": 0,
            "unconfirmed": 0,
        }


# Checks that several operators do not multiply the work.
async def test_answers_are_shared_for_a_moment(
    settings: Settings, engine: AsyncEngine, redis: Redis
) -> None:
    """Within the configured time, the same reading is returned to everybody."""
    async with (
        open_demo_app(settings, system_metrics_max_age_seconds=60) as app,
        open_visitor(app) as visitor,
        open_browser(app) as operator,
    ):
        await sign_in(operator)
        before = (await operator.get(SYSTEM_PATH)).json()
        await visitor.make_ready()

        assert (await operator.get(SYSTEM_PATH)).json() == before


# --- Outages ---


# Starts an application one of whose servers cannot be reached.
async def look_during_outage(settings: Settings, **changes: Any) -> dict[str, Any]:
    """Return what a signed-in operator sees.

    Args:
        settings: Settings of the test, with both servers.
        **changes: Settings with a broken address.
    """
    async with open_demo_app(settings) as app, open_browser(app) as browser:
        await sign_in(browser)
        cookie = browser.cookies[OPERATOR_COOKIE]
    broken = settings.model_copy(update={"health_check_timeout_seconds": 0.5} | changes)
    app: FastAPI = create_app(broken)
    async with app.router.lifespan_context(app), open_browser(app) as browser:
        assert (await sign_in(browser)).status_code in (200, 503)
        answer = await browser.get(
            SYSTEM_PATH, headers={"Cookie": f"{OPERATOR_COOKIE}={cookie}"}
        )
        assert answer.status_code == 200
        return answer.json()


# Checks the view without PostgreSQL.
async def test_postgres_outage_is_shown_as_unavailable(settings: Settings) -> None:
    """The queues in PostgreSQL are null. Redis and the workers are still shown."""
    async with open_proxy("127.0.0.1", 9) as proxy:
        port = proxy.port
    body = await look_during_outage(
        settings, database_url=through_proxy(settings.database_url, port)
    )

    for part in ("outbox", "jobs", "offers", "rejected_messages"):
        assert body[part] is None
    assert body["stream"] is not None
    assert {worker["state"] for worker in body["workers"]} == {"NOT_SEEN"}


# Checks the view without Redis.
async def test_redis_outage_is_shown_as_unavailable(settings: Settings) -> None:
    """Nobody can say whether the workers run, so nobody claims that they stopped."""
    async with open_proxy("127.0.0.1", 9) as proxy:
        port = proxy.port
    body = await look_during_outage(
        settings, redis_url=through_proxy(settings.redis_url, port)
    )

    assert body["stream"] is None
    assert body["outbox"] is not None
    for worker in body["workers"]:
        assert worker["state"] == "UNKNOWN"
        assert worker["running_instances"] is None
        assert worker["last_heartbeat_at"] is None


# Checks that an outage does not open the door.
async def test_nobody_signs_in_while_attempts_cannot_be_counted(
    settings: Settings,
) -> None:
    """Without Redis there is no limit for guessing, so there is no sign-in either."""
    async with open_proxy("127.0.0.1", 9) as proxy:
        port = proxy.port
    async with (
        open_demo_app(
            settings, redis_url=through_proxy(settings.redis_url, port)
        ) as app,
        open_browser(app) as browser,
    ):
        response = await sign_in(browser)

    assert response.status_code == 503
    assert "set-cookie" not in response.headers
