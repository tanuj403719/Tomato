"""Tests of what a visitor sees in the control center.

Orders, payments, offers and acceptances go through the real API and the real services
of the workers. So the tests compare the control center with what has really happened.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.postgres import create_session_factory, read_only_transaction
from app.models import DemoSessionRecord, DispatchJob, Order, OutboxEvent, RiderOffer
from app.repositories.demo_sessions import DemoSession
from app.repositories.rider_locations import RiderLocationRepository
from app.schemas.operations import OverviewResponse
from app.services.operations import OperationsService
from tests.integration.demo import (
    DEMO_HEADER,
    SESSION_PATH,
    open_browser,
    open_demo_app,
)
from tests.integration.dispatch import make_dispatcher, pass_time
from tests.integration.operations import (
    DEMO_OPERATIONS_PATH,
    VIEWS,
    Visitor,
    open_visitor,
    run_workers,
    start_visit,
)
from tests.integration.rider_locations import KM_PER_DEGREE, make_repository
from tests.integration.workers import breakable_redis

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]

UNKNOWN_ID = "3fa85f64-5717-4562-b3fc-2c963f66afa6"
ALL_PATHS = [f"{DEMO_OPERATIONS_PATH}/{view}" for view in VIEWS] + [
    f"{DEMO_OPERATIONS_PATH}/orders/{UNKNOWN_ID}"
]


# Lets every order be offered to three riders, as in the demonstration.
@pytest.fixture
def settings(settings: Settings) -> Settings:
    """Return the usual settings with three offers at the same time.

    Args:
        settings: Settings of the test.
    """
    return settings.model_copy(update={"dispatch_offer_batch_size": 3})


# Provides a visitor with a new demonstration.
@pytest.fixture
async def visitor(client: AsyncClient) -> AsyncIterator[Visitor]:
    """Yield somebody who has just started a demonstration.

    Args:
        client: Client for the application.
    """
    yield await start_visit(client)


# --- Access ---


# Checks that the endpoints do not exist unless they are wanted.
@pytest.mark.parametrize("path", ALL_PATHS)
async def test_disabled_demo_mode_has_no_control_center(
    settings: Settings, path: str
) -> None:
    """With the demonstration switched off, every address answers 404."""
    async with (
        open_demo_app(settings, demo_mode_enabled=False) as app,
        open_browser(app) as browser,
    ):
        assert (await browser.get(path)).status_code == 404


# Checks that nobody can look without a session.
@pytest.mark.parametrize("path", ALL_PATHS)
async def test_control_center_needs_a_demo_session(
    client: AsyncClient, path: str
) -> None:
    """Without a cookie, with a wrong one, and with only an actor's token: 401."""
    assert (await client.get(path)).status_code == 401
    headers = {"Cookie": "tomato_demo_session=guessed"}
    assert (await client.get(path, headers=headers)).status_code == 401

    session = await client.post(
        SESSION_PATH,
        json={"access_code": "integration-test-access-code"},
        headers=DEMO_HEADER,
    )
    token = session.json()["restaurants"][0]["token"]
    client.cookies.clear()
    answer = await client.get(path, headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 401


# Checks that the end of a session ends the view as well.
@pytest.mark.parametrize("how", ["ended", "expired"])
async def test_control_center_closes_with_the_session(
    visitor: Visitor, engine: AsyncEngine, how: str
) -> None:
    """The cookie is still there, but nothing can be read any more."""
    now = datetime.now(UTC)
    values = {"ended_at": now} if how == "ended" else {"expires_at": now}
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(DemoSessionRecord)
            .where(DemoSessionRecord.id == visitor.id)
            .values(**values)
        )

    for view in VIEWS:
        assert (await visitor.request(view)).status_code == 401


# Checks that private data does not remain in a cache.
@pytest.mark.parametrize("view", VIEWS)
async def test_answers_are_not_cached(visitor: Visitor, view: str) -> None:
    """Neither the browser nor a proxy may keep an answer."""
    response = await visitor.request(view)

    assert response.headers["cache-control"] == "no-store"


# Checks that a page can notice a new demonstration.
@pytest.mark.parametrize("view", VIEWS)
async def test_answers_name_their_demonstration(visitor: Visitor, view: str) -> None:
    """All tabs share the cookie, so another tab can replace the session unseen."""
    before = await visitor.request(view)
    assert before.headers["x-demo-session"] == str(visitor.id)

    ended = await visitor.browser.delete(SESSION_PATH, headers=DEMO_HEADER)
    assert ended.status_code == 204
    replacement = await start_visit(visitor.browser)

    after = await visitor.request(view)
    assert after.headers["x-demo-session"] == str(replacement.id)
    assert replacement.id != visitor.id


# Checks the most important promise.
async def test_two_demonstrations_stay_separate(
    settings: Settings, engine: AsyncEngine, redis: Redis
) -> None:
    """Both visitors have orders and riders. Neither sees anything of the other."""
    async with (
        open_demo_app(settings) as app,
        open_visitor(app, "192.0.2.1") as first,
        open_visitor(app, "192.0.2.2") as second,
    ):
        await first.go_online(0, 1, 2)
        await second.go_online(0)
        mine = [await first.make_ready(), await first.make_ready()]
        theirs = await second.make_ready()
        await run_workers(engine, redis, settings)
        await second.accept(0, theirs)

        overview = await first.look("overview")
        assert overview["riders"]["online"] == 3
        assert overview["orders"]["total"] == 2
        assert overview["orders"]["assigned"] == 0
        assert overview["capacity"]["occupied"] == 0
        assert overview["open_offers"] == 6
        assert overview["pipeline"]["events_published"] == 2
        riders = (await first.look("riders"))["riders"]
        assert {rider["id"] for rider in riders} == {r.id for r in first.riders}
        orders = (await first.look("orders"))["orders"]
        assert {order["id"] for order in orders} == set(mine)
        activity = (await first.look("activity", limit=100))["entries"]
        assert {entry["order_id"] for entry in activity} == set(mine)
        assert (await first.look("metrics"))["orders"] == 2

        # Guessing the ID of a foreign order looks exactly like guessing nonsense.
        foreign = await first.request(f"orders/{theirs}")
        unknown = await first.request(f"orders/{UNKNOWN_ID}")
        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json() == unknown.json()
        assert (await first.look("activity", order_id=theirs))["entries"] == []

        # Asking for another session by its ID changes nothing.
        for name in ("demo_session_id", "session_id", "scope", "restaurant_id"):
            answer = await first.look("overview", **{name: str(second.id)})
            assert answer["orders"]["total"] == 2
        for name in ("X-Demo-Session-Id", "X-Demo-Session"):
            answer = await first.browser.get(
                f"{DEMO_OPERATIONS_PATH}/overview", headers={name: str(second.id)}
            )
            assert answer.json()["orders"]["total"] == 2
            assert answer.headers["x-demo-session"] == str(first.id)

        # A bookmark from another list only marks a place in the own one.
        page = await second.look("activity", limit=1)
        entries = await first.look("activity", limit=100, cursor=page["next_cursor"])
        assert {entry["order_id"] for entry in entries["entries"]} <= set(mine)


# Checks that ordinary orders stay invisible as well.
async def test_ordinary_orders_are_not_shown(
    visitor: Visitor, engine: AsyncEngine
) -> None:
    """An order of the same restaurant without the session does not count.

    The API cannot create one. The queries compare the session nevertheless.
    """
    order_id = await visitor.place()
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(Order)
            .where(Order.id == uuid.UUID(order_id))
            .values(demo_session_id=None)
        )

    assert (await visitor.look("overview"))["orders"]["total"] == 0
    assert (await visitor.look("activity"))["entries"] == []
    assert (await visitor.request(f"orders/{order_id}")).status_code == 404


# --- Overview ---


# Checks the numbers at every stage of an order.
async def test_overview_follows_an_order(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """From the empty start to the delivery, every number is what really happened."""

    # Reads only the numbers that change.
    async def numbers() -> dict[str, Any]:
        """Return a small extract of the overview."""
        body = await visitor.look("overview")
        orders, capacity, pipeline = body["orders"], body["capacity"], body["pipeline"]
        return {
            "active": orders["active"],
            "awaiting": orders["awaiting_assignment"],
            "assigned": orders["assigned"],
            "delivered": orders["delivered"],
            "offers": body["open_offers"],
            "occupied": capacity["occupied"],
            "free": capacity["free"],
            "waiting": pipeline["events_waiting"],
            "published": pipeline["events_published"],
            "searching": pipeline["jobs_searching"],
            "finished": pipeline["jobs_finished"],
        }

    nothing = dict.fromkeys(await numbers(), 0) | {"free": 9}
    assert await numbers() == nothing

    await visitor.go_online(0, 1, 2)
    await visitor.place()
    assert await numbers() == nothing | {"active": 1}

    order_id = await visitor.make_ready()
    ready = nothing | {"active": 2, "awaiting": 1}
    assert await numbers() == ready | {"waiting": 1}

    await run_workers(engine, redis, settings)
    offered = ready | {"published": 1, "searching": 1, "offers": 3}
    assert await numbers() == offered

    await visitor.accept(1, order_id)
    assigned = nothing | {
        "active": 2,
        "assigned": 1,
        "occupied": 1,
        "free": 8,
        "published": 1,
        "finished": 1,
    }
    assert await numbers() == assigned

    await visitor.advance(order_id, "PICKED_UP", visitor.riders[1])
    assert await numbers() == assigned
    await visitor.advance(order_id, "DELIVERED", visitor.riders[1])
    assert await numbers() == nothing | {
        "active": 1,
        "delivered": 1,
        "published": 1,
        "finished": 1,
    }


# Checks that the parts of the overview fit together.
async def test_overview_counts_every_status(visitor: Visitor) -> None:
    """Statuses without orders are listed with zero, so no page has to guess."""
    await visitor.place()
    await visitor.place()

    orders = (await visitor.look("overview"))["orders"]

    assert orders["by_status"] == {
        "PLACED": 2,
        "ACCEPTED": 0,
        "READY": 0,
        "PICKED_UP": 0,
        "DELIVERED": 0,
        "CANCELLED": 0,
    }
    assert orders["total"] == 2
    assert orders["cancelled"] == 0


# Checks that only riders who are online count as available.
async def test_capacity_of_offline_riders_is_kept_apart(
    visitor: Visitor, redis: Redis, settings: Settings
) -> None:
    """One rider is online, one has been silent for too long, one never appeared."""
    await visitor.go_online(0, 1)
    await age_demo_rider(redis, settings, visitor, 1, 61)

    body = await visitor.look("overview")

    assert body["riders"] == {"total": 3, "online": 1, "offline": 2}
    assert body["capacity"] == {
        "total": 9,
        "occupied": 0,
        "free": 9,
        "free_online": 3,
    }


# Simulates that a rider of a demonstration has been silent for a while.
async def age_demo_rider(
    redis: Redis, settings: Settings, visitor: Visitor, number: int, seconds: float
) -> None:
    """Move a rider's last update into the past, instead of waiting.

    Args:
        redis: Client for the Redis server.
        settings: Settings with the key prefix.
        visitor: The visitor.
        number: Place of the rider in the list.
        seconds: How much older the update becomes.
    """
    keys = [
        key
        async for key in redis.scan_iter(
            match=f"{settings.redis_key_prefix}:demo-riders:*", count=1000
        )
        if str(visitor.id) in key and key.endswith("last_seen")
    ]
    assert len(keys) == 1
    await redis.zincrby(keys[0], -seconds * 1000, visitor.riders[number].id)


# --- Riders ---


# Checks presence, load and offers of each rider.
async def test_riders_have_presence_and_load(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """An offline rider keeps the last position. Nothing is made up for the third."""
    await visitor.go_online(0, 1)
    first = await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await visitor.accept(0, first)
    await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await age_demo_rider(redis, settings, visitor, 1, 61)

    body = await visitor.look("riders")

    assert body["is_presence_known"] is True
    assert body["online_timeout_seconds"] == 60
    assert body["search_radius_km"] == 3
    busy, silent, unseen = body["riders"]
    assert [rider["name"] for rider in body["riders"]] == [
        "Demo Rider 1",
        "Demo Rider 2",
        "Demo Rider 3",
    ]
    assert (busy["is_online"], busy["active_orders"], busy["free_capacity"]) == (
        True,
        1,
        2,
    )
    assert busy["open_offers"] == 1
    assert busy["location"] == {
        "lat": pytest.approx(visitor.latitude + 0.5 / KM_PER_DEGREE, abs=1e-4),
        "lng": pytest.approx(visitor.longitude, abs=1e-4),
    }
    age = datetime.now(UTC) - datetime.fromisoformat(busy["last_seen_at"])
    assert 0 <= age.total_seconds() < 30

    assert silent["is_online"] is False
    assert silent["location"] is not None
    assert silent["last_seen_at"] is not None
    # Presence and offers are two different things: the offer is still valid.
    assert silent["open_offers"] == 1

    assert unseen["is_online"] is False
    assert unseen["location"] is None
    assert unseen["last_seen_at"] is None
    assert unseen["active_orders"] == 0


# Checks that an expired offer is not called open, although it is still stored as
# PENDING.
async def test_overdue_offers_do_not_count(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The time decides, not the worker that has not closed the offer yet."""
    await visitor.go_online(0)
    order_id = await visitor.make_ready()
    await run_workers(engine, redis, settings)
    assert (await visitor.look("overview"))["open_offers"] == 1

    await pass_time(engine, uuid.UUID(order_id), 31)

    assert (await visitor.look("overview"))["open_offers"] == 0
    assert (await visitor.look("riders"))["riders"][0]["open_offers"] == 0


# --- Orders ---


# Checks filters and what is shown.
async def test_orders_can_be_filtered(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Both statuses can be combined, and the customer's address is left out."""
    placed = await visitor.place()
    await visitor.go_online(0)
    offered = await visitor.make_ready()
    await run_workers(engine, redis, settings)
    waiting = await visitor.make_ready()

    # Lists the IDs that match a filter.
    async def find(**query: Any) -> list[str]:
        """Return the IDs in the sequence of the answer.

        Args:
            **query: The filter.
        """
        return [
            order["id"] for order in (await visitor.look("orders", **query))["orders"]
        ]

    assert await find() == [waiting, offered, placed]
    assert await find(status="PLACED") == [placed]
    assert await find(status=["PLACED", "READY"]) == [waiting, offered, placed]
    assert await find(dispatch_status="OFFER_PENDING") == [offered]
    assert await find(status="READY", dispatch_status="NOT_STARTED") == [waiting]
    assert await find(status="DELIVERED") == []

    order = (await visitor.look("orders", status="PLACED"))["orders"][0]
    assert order["payment_status"] == "PENDING"
    assert order["customer_id"] == visitor.customer.id
    assert order["restaurant_id"] == visitor.restaurant.id
    assert order["rider_id"] is None
    assert "Test Street" not in str(order)


# Checks reading page by page.
async def test_orders_are_read_page_by_page(visitor: Visitor) -> None:
    """Every order appears exactly once, also if new ones arrive meanwhile."""
    ids = [await visitor.place() for _ in range(5)]

    first = await visitor.look("orders", limit=2)
    await visitor.place()
    second = await visitor.look("orders", limit=2, cursor=first["next_cursor"])
    third = await visitor.look("orders", limit=2, cursor=second["next_cursor"])

    found = [order["id"] for page in (first, second, third) for order in page["orders"]]
    assert found == ids[::-1]
    assert third["next_cursor"] is None


# Checks that arbitrary input is refused.
@pytest.mark.parametrize(
    ("view", "query"),
    [
        ("orders", {"limit": 0}),
        ("orders", {"limit": 51}),
        ("orders", {"status": "COOKING"}),
        ("orders", {"dispatch_status": "LOST"}),
        ("orders", {"cursor": "nonsense"}),
        ("activity", {"limit": 101}),
        ("activity", {"kind": "EVERYTHING"}),
        ("activity", {"order_id": "1"}),
        ("activity", {"cursor": "nonsense"}),
        ("orders/1", {}),
    ],
)
async def test_invalid_questions_are_refused(
    visitor: Visitor, view: str, query: dict[str, Any]
) -> None:
    """The answer is 422 and never a server error."""
    assert (await visitor.request(view, **query)).status_code == 422


# Checks everything that is known about one order.
async def test_trace_of_an_order(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """History, event, search and offers are what the tables contain."""
    await visitor.go_online(0, 1, 2)
    order_id = await visitor.make_ready()

    waiting = await visitor.look(f"orders/{order_id}")
    assert waiting["event"]["published_at"] is None
    assert waiting["search"] is None
    assert waiting["offers"] == []

    await run_workers(engine, redis, settings)
    searching = await visitor.look(f"orders/{order_id}")
    assert searching["search"]["offer_rounds"] == 1
    assert searching["search"]["finished_at"] is None
    assert searching["search"]["next_step_at"] is not None

    await visitor.accept(2, order_id)
    await visitor.deliver(2, order_id)
    trace = await visitor.look(f"orders/{order_id}")

    assert trace["order"]["rider_id"] == visitor.riders[2].id
    assert trace["order"]["dispatch_status"] == "COMPLETED"
    assert [step["status"] for step in trace["history"]] == [
        "PLACED",
        "ACCEPTED",
        "READY",
        "PICKED_UP",
        "DELIVERED",
    ]
    assert trace["event"]["attempts"] == 1
    assert trace["event"]["published_at"] is not None
    assert trace["search"]["next_step_at"] is None
    assert trace["search"]["finished_at"] is not None
    offers = {offer["rider_id"]: offer for offer in trace["offers"]}
    winner = offers.pop(visitor.riders[2].id)
    assert winner["status"] == "ACCEPTED"
    assert winner["responded_at"] is not None
    assert len(offers) == 2
    for offer in offers.values():
        assert offer["status"] == "CANCELLED"
        assert offer["responded_at"] is None


# Checks an order that was not cooked yet.
async def test_trace_before_dispatch(visitor: Visitor) -> None:
    """There is no event and no search before READY, and the answer says so."""
    trace = await visitor.look(f"orders/{await visitor.place()}")

    assert trace["event"] is None
    assert trace["search"] is None
    assert [step["status"] for step in trace["history"]] == ["PLACED"]


# --- Timeline ---


# Checks a complete delivery.
async def test_timeline_of_a_delivery(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Every entry comes from a stored record, with exactly the time stored there."""
    await visitor.go_online(0, 1, 2)
    order_id = await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await visitor.accept(0, order_id)
    await visitor.deliver(0, order_id)

    entries = (await visitor.look("activity", limit=100))["entries"][::-1]

    story = [
        (entry["kind"], entry["order_status"])
        for entry in entries
        if entry["kind"] != "OFFER_CREATED"
    ]
    assert story == [
        ("STATUS_CHANGED", "PLACED"),
        ("PAYMENT_RECEIVED", None),
        ("STATUS_CHANGED", "ACCEPTED"),
        ("STATUS_CHANGED", "READY"),
        ("EVENT_CREATED", None),
        ("EVENT_PUBLISHED", None),
        ("JOB_CREATED", None),
        ("OFFER_ACCEPTED", None),
        ("OFFER_CANCELLED", None),
        ("OFFER_CANCELLED", None),
        ("JOB_FINISHED", None),
        ("STATUS_CHANGED", "PICKED_UP"),
        ("STATUS_CHANGED", "DELIVERED"),
    ]
    assert len({entry["id"] for entry in entries}) == len(entries) == 16
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_kind.setdefault(entry["kind"], []).append(entry)
    riders = [rider.id for rider in visitor.riders]
    assert sorted(e["rider_id"] for e in by_kind["OFFER_CREATED"]) == sorted(riders)
    [accepted] = by_kind["OFFER_ACCEPTED"]
    assert accepted["rider_id"] == riders[0]
    cancelled = by_kind["OFFER_CANCELLED"]
    assert sorted(entry["rider_id"] for entry in cancelled) == sorted(riders[1:])
    # Nobody has stored when. So nobody claims to know.
    assert all(entry["occurred_at"] is None for entry in cancelled)
    assert by_kind["EVENT_PUBLISHED"][0]["attempts"] == 1
    assert by_kind["JOB_FINISHED"][0]["attempts"] == 1

    async with AsyncSession(engine) as session:
        stored = (
            await session.execute(
                select(
                    Order.paid_at,
                    OutboxEvent.published_at,
                    DispatchJob.finished_at,
                    RiderOffer.responded_at,
                )
                .join(OutboxEvent, OutboxEvent.order_id == Order.id)
                .join(DispatchJob, DispatchJob.order_id == Order.id)
                .join(RiderOffer, RiderOffer.order_id == Order.id)
                .where(RiderOffer.responded_at.is_not(None))
                .where(Order.id == uuid.UUID(order_id))
            )
        ).one()
    kinds = ("PAYMENT_RECEIVED", "EVENT_PUBLISHED", "JOB_FINISHED", "OFFER_ACCEPTED")
    shown = [datetime.fromisoformat(by_kind[kind][0]["occurred_at"]) for kind in kinds]
    assert shown == list(stored)


# Checks a search in which nobody answers.
async def test_timeline_of_expired_offers(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings, stop: Any
) -> None:
    """The entry carries the stored deadline, not the moment a worker noticed it."""
    await visitor.go_online(0, 1)
    order_id = await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await pass_time(engine, uuid.UUID(order_id), 31)
    await make_dispatcher(engine, redis, settings).process_due_jobs(stop)

    expired = (await visitor.look("activity", kind="OFFER_EXPIRED"))["entries"]

    assert len(expired) == 2
    offers = (await visitor.look(f"orders/{order_id}"))["offers"]
    deadlines = {o["expires_at"] for o in offers if o["status"] == "EXPIRED"}
    assert {entry["occurred_at"] for entry in expired} == deadlines


# Checks filters and pages.
async def test_timeline_is_filtered_and_read_page_by_page(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """The pages together give exactly the whole list, in the same sequence."""
    await visitor.go_online(0, 1, 2)
    first, second = await visitor.make_ready(), await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await visitor.accept(0, first)

    everything = (await visitor.look("activity", limit=100))["entries"]
    pages: list[dict[str, Any]] = []
    query: dict[str, Any] = {"limit": 4}
    while True:
        page = await visitor.look("activity", **query)
        assert 1 <= len(page["entries"]) <= 4
        pages += page["entries"]
        if page["next_cursor"] is None:
            break
        query["cursor"] = page["next_cursor"]
    assert pages == everything
    # These two stand behind their cause, although their stored time is a little
    # earlier.
    moved = {"EVENT_CREATED", "JOB_FINISHED"}
    times = [
        entry["occurred_at"]
        for entry in everything
        if entry["occurred_at"] and entry["kind"] not in moved
    ]
    assert all(
        datetime.fromisoformat(newer) >= datetime.fromisoformat(older)
        for newer, older in pairwise(times)
    )

    of_second = (await visitor.look("activity", order_id=second, limit=100))["entries"]
    assert of_second == [e for e in everything if e["order_id"] == second]
    kinds = ["OFFER_ACCEPTED", "OFFER_CANCELLED"]
    answers = (await visitor.look("activity", kind=kinds))["entries"]
    assert answers == [e for e in everything if e["kind"] in kinds]
    assert len(answers) == 3


# Checks failures on the way to Redis.
async def test_timeline_and_overview_show_failures(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """A failed attempt is a retry. An unusable event is rejected, with its reason."""
    order_id = await visitor.make_ready()
    mine = OutboxEvent.order_id == uuid.UUID(order_id)
    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(mine)
            .values(attempt_count=2, last_error="Redis unavailable")
        )

    pipeline = (await visitor.look("overview"))["pipeline"]
    assert (pipeline["events_waiting"], pipeline["events_retrying"]) == (1, 1)
    trace = await visitor.look(f"orders/{order_id}")
    assert trace["event"]["attempts"] == 2
    assert trace["event"]["last_error"] == "Redis unavailable"

    async with AsyncSession(engine) as session, session.begin():
        await session.execute(
            update(OutboxEvent)
            .where(mine)
            .values(rejected_at=func.now(), last_error="Invalid payload")
        )
    pipeline = (await visitor.look("overview"))["pipeline"]
    assert (pipeline["events_waiting"], pipeline["events_rejected"]) == (0, 1)
    [rejected] = (await visitor.look("activity", kind="EVENT_REJECTED"))["entries"]
    assert rejected["reason"] == "Invalid payload"


# --- Durations ---


# Checks the calculation against the tables.
async def test_timings_come_from_stored_times(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """Only orders that have reached the end of a stretch are counted."""
    empty = await visitor.look("metrics")
    assert empty["orders"] == 0
    assert empty["first_order_at"] is None
    assert all(
        (t["count"], t["shortest_ms"], t["median_ms"], t["longest_ms"])
        == (0, None, None, None)
        for t in empty["timings"]
    )

    await visitor.go_online(0, 1, 2)
    delivered, offered = await visitor.make_ready(), await visitor.make_ready()
    await run_workers(engine, redis, settings)
    await visitor.accept(0, delivered)
    await visitor.deliver(0, delivered)
    await visitor.place()

    body = await visitor.look("metrics")

    assert body["orders"] == 3
    timings = {timing["name"]: timing for timing in body["timings"]}
    assert {name: timing["count"] for name, timing in timings.items()} == {
        "READY_TO_PUBLISHED": 2,
        "READY_TO_FIRST_OFFER": 2,
        "READY_TO_ASSIGNED": 1,
        "OFFER_TO_ACCEPTED": 1,
        "CREATED_TO_DELIVERED": 1,
    }
    for timing in timings.values():
        assert 0 <= timing["shortest_ms"] <= timing["median_ms"] <= timing["longest_ms"]

    trace = await visitor.look(f"orders/{delivered}")
    times = {step["status"]: step["changed_at"] for step in trace["history"]}
    seconds = datetime.fromisoformat(times["DELIVERED"]) - datetime.fromisoformat(
        trace["order"]["created_at"]
    )
    expected = round(seconds.total_seconds() * 1000)
    assert timings["CREATED_TO_DELIVERED"]["median_ms"] == expected
    assert (await visitor.look(f"orders/{offered}"))["offers"]


# --- Costs and side effects ---


# Checks that the work does not grow with the number of orders.
async def test_number_of_queries_is_constant(
    visitor: Visitor, engine: AsyncEngine, settings: Settings, redis: Redis
) -> None:
    """One order or many: each view asks PostgreSQL equally often."""
    statements: list[str] = []

    # Notes every statement.
    def note(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Remember an SQL statement.

        Args:
            _connection: Connection that is used.
            _cursor: Cursor that is used.
            statement: The SQL text.
            *_rest: Parameters.
        """
        if statement.startswith(("SELECT", "WITH")):
            statements.append(statement)

    # Counts the statements of all views.
    async def count() -> int:
        """Look at everything once and return the number of statements."""
        statements.clear()
        locations = make_repository(redis, settings)
        demo = make_demo(visitor)
        async with create_session_factory(engine)() as session:
            service = OperationsService(session, locations)
            await service.read_overview(demo)
            await service.read_fleet(demo)
            await service.list_orders(demo, [], [], None, 20)
            await service.list_activity(demo, [], None, None, 50)
            await service.read_timings(demo)
        return len(statements)

    event.listen(engine.sync_engine, "before_cursor_execute", note)
    await visitor.make_ready()
    few = await count()
    for _ in range(5):
        await visitor.make_ready()
    many = await count()

    assert few == many
    assert few < 20


# Rebuilds the session object that the cookie leads to.
def make_demo(visitor: Visitor) -> DemoSession:
    """Return the trusted description of a visitor's session.

    Args:
        visitor: The visitor.
    """
    return DemoSession(
        id=visitor.id,
        customer_ids=[uuid.UUID(customer.id) for customer in visitor.customers],
        restaurant_ids=[uuid.UUID(place.id) for place in visitor.restaurants],
        rider_ids=[uuid.UUID(rider.id) for rider in visitor.riders],
        expires_at=datetime(2100, 1, 1, tzinfo=UTC),
    )


# Checks that looking changes nothing.
async def test_looking_changes_nothing(
    visitor: Visitor, engine: AsyncEngine, redis: Redis, settings: Settings
) -> None:
    """All rows of an order are the same before and after every view was opened."""
    await visitor.go_online(0, 1, 2)
    order_id = await visitor.make_ready()
    await run_workers(engine, redis, settings)

    # Reads the version of every row. PostgreSQL gives a changed row a new one.
    async def versions() -> list[Any]:
        """Return the internal version numbers of all rows of the order."""
        async with AsyncSession(engine) as session:
            result: list[Any] = []
            for table, column in (
                ("orders", "id"),
                ("outbox_events", "order_id"),
                ("dispatch_jobs", "order_id"),
                ("rider_offers", "order_id"),
                ("order_status_history", "order_id"),
            ):
                rows = await session.execute(
                    text(f"SELECT id, xmin::text FROM {table} WHERE {column} = :id"),
                    {"id": uuid.UUID(order_id)},
                )
                result += sorted((str(row[0]), row[1]) for row in rows)
            return result

    before = await versions()
    for view in (*VIEWS, f"orders/{order_id}"):
        await visitor.look(view)

    assert await versions() == before


# Checks the safety net below the code.
async def test_monitoring_transactions_cannot_write(
    engine: AsyncEngine, visitor: Visitor
) -> None:
    """PostgreSQL itself refuses a change, and the session is usable afterwards."""
    async with create_session_factory(engine)() as session:
        with pytest.raises(DBAPIError, match="read-only"):
            async with read_only_transaction(session):
                await session.execute(
                    update(Order)
                    .where(Order.demo_session_id == visitor.id)
                    .values(total_amount=1)
                )
        async with session.begin():
            assert await session.scalar(select(func.count()).select_from(Order)) >= 0


# --- Outages ---


# Checks the honest answer when nobody knows who is online.
async def test_unknown_presence_is_not_called_offline(
    visitor: Visitor, engine: AsyncEngine, settings: Settings
) -> None:
    """Redis cannot be reached. The numbers of PostgreSQL are still there."""
    await visitor.place()
    demo = make_demo(visitor)
    async with (
        breakable_redis(settings) as (proxy, broken),
        create_session_factory(engine)() as session,
    ):
        await proxy.stop()
        locations = RiderLocationRepository(broken, settings.redis_key_prefix, 60)
        service = OperationsService(session, locations)

        fleet = await service.read_fleet(demo)
        overview = OverviewResponse.from_overview(await service.read_overview(demo))

    assert fleet.is_presence_known is False
    assert len(fleet.riders) == 3
    assert overview.riders.total == 3
    assert overview.riders.online is None
    assert overview.riders.offline is None
    assert overview.capacity.free == 9
    assert overview.capacity.free_online is None
    assert overview.orders.total == 1


# Checks what a page gets while a server is down.
async def test_outage_gives_503_instead_of_zeros(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without Redis, the cookie cannot be checked. So there is no answer at all."""
    async with open_demo_app(settings) as app, open_visitor(app) as visitor:
        # Imitates a server that is not there.
        async def refuse(*_args: Any, **_options: Any) -> None:
            """Fail like a client without a connection.

            Args:
                *_args: Command.
                **_options: Its options.
            """
            raise RedisConnectionError("refused")

        monkeypatch.setattr(app.state.redis, "execute_command", refuse)
        response = await visitor.request("overview")

    assert response.status_code == 503
    assert "refused" not in response.text
