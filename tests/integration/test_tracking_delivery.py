"""Test of a customer who watches a complete delivery."""

import asyncio
import uuid

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.workers.dispatch_worker import run_worker
from tests.integration.acceptance import accept
from tests.integration.order_api import create_actors, order_body, place_order
from tests.integration.outbox import make_publisher
from tests.integration.rider_locations import (
    RESTAURANT_LATITUDE,
    RESTAURANT_LONGITUDE,
)
from tests.integration.test_payment_webhook import make_event, send
from tests.integration.tracking import (
    follow,
    is_idle,
    ping,
    serve,
    set_status,
    wait_until_listening,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("no_old_jobs", "no_old_events"),
]


# Follows an order from the first to the last moment.
async def test_customer_watches_a_complete_delivery(
    engine: AsyncEngine, redis: Redis, settings: Settings, stop: asyncio.Event
) -> None:
    """Every step arrives in the stream, caused by nothing but notifications.

    The server and the dispatch worker are the real ones, and nothing is written into
    the database directly.
    """
    settings = settings.model_copy(
        update={
            "tracking_refresh_interval_seconds": 600,
            "dispatch_scheduler_poll_interval_seconds": 0.05,
            "dispatch_stream_block_ms": 200,
        }
    )
    latitude, longitude = RESTAURANT_LATITUDE, RESTAURANT_LONGITUDE

    async with serve(settings) as server:
        worker = asyncio.create_task(run_worker(settings, stop))
        [customer] = await create_actors(server.client, "customers")
        [restaurant] = await create_actors(server.client, "restaurants")
        [rider] = await create_actors(server.client, "riders")
        await ping(server, rider, latitude, longitude)
        placed = await place_order(server.client, customer, order_body(restaurant))
        order_id = uuid.UUID(placed.json()["id"])

        async with follow(server, customer, order_id) as stream:
            assert (await stream.next("snapshot"))["status"] == "PLACED"
            await wait_until_listening(server, order_id)
            assert (await send(server.client, make_event(order_id))).is_success
            await stream.until(payment_status="SUCCEEDED")
            await set_status(server, restaurant, order_id, "ACCEPTED")
            await stream.until(status="ACCEPTED")
            await set_status(server, restaurant, order_id, "READY")
            await stream.until(status="READY")
            assert (
                await make_publisher(engine, redis, settings).publish_batch(stop)
            ).claimed == 1
            waiting = await stream.until(dispatch_status="OFFER_PENDING")
            assert waiting["rider_id"] is None

            offers = await server.client.get(
                f"/api/riders/{rider.id}/offers", headers=rider.headers
            )
            [offer] = offers.json()
            accepted = await accept(
                server.client, uuid.UUID(rider.id), offer["offer_id"], rider
            )
            assert accepted.status_code == 200
            assigned = await stream.until(dispatch_status="ASSIGNED")
            assert assigned["rider_id"] == rider.id
            assert assigned["rider_location"] is not None

            for status in ("READY", "PICKED_UP"):
                if status == "PICKED_UP":
                    await set_status(server, rider, order_id, status)
                    await stream.until(status=status)
                for _ in range(3):
                    latitude += 0.001
                    await ping(server, rider, latitude, longitude)
                    moved = await stream.next("tracking_update")
                    assert moved["status"] == status
                    assert moved["rider_location"]["lat"] == pytest.approx(
                        latitude, abs=0.00001
                    )
            await set_status(server, rider, order_id, "DELIVERED")
            final = await stream.next("completed")
            assert (final["status"], final["dispatch_status"]) == (
                "DELIVERED",
                "COMPLETED",
            )
            assert final["rider_location"] is None
            await stream.expect_end()

        stop.set()
        await worker
        assert is_idle(server.gateway)
