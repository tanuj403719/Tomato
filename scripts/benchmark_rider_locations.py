"""Measure rider location updates and searches on this computer.

Run from the project root while the containers are running:

    uv run python -m scripts.benchmark_rider_locations

It uses a temporary PostgreSQL database and its own Redis keys, and removes both
afterwards. Requests are sent one after another, so the results are latencies.
They say nothing about how many riders a production system can handle.
"""

import asyncio
import math
import os
import random
import statistics
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from alembic import command
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.security import Actor, ActorRole, create_access_token
from app.db.postgres import create_postgres_engine, create_session_factory
from app.db.redis import create_redis_client
from app.dependencies.riders import create_rider_location_service
from tests.integration.database import alembic_config, temporary_database

DATASET_SIZES = (100, 1_000, 10_000)
SAMPLES = 1_000
CITY_RADIUS_KM = 20
LATITUDE, LONGITUDE = 28.61, 77.03
PORT = 8018

# Every rider has 5 delivered orders. Every third rider also carries as many
# active orders as they can, so searches have to filter them out.
FILL_DATABASE = """
INSERT INTO customers (id, name) VALUES (gen_random_uuid(), 'Benchmark');
INSERT INTO restaurants (id, name, address, latitude, longitude)
    VALUES (gen_random_uuid(), 'Benchmark', 'Street', 28.61, 77.03);
INSERT INTO riders (id, name, capacity)
    SELECT gen_random_uuid(), 'Rider ' || n, 1 + n % 3
    FROM generate_series(1, {size}) n;
INSERT INTO orders (id, restaurant_id, customer_id, rider_id, delivery_address,
        delivery_latitude, delivery_longitude, current_status, dispatch_status,
        payment_status, paid_at, total_amount, idempotency_key,
        request_fingerprint)
    SELECT gen_random_uuid(), (SELECT id FROM restaurants),
        (SELECT id FROM customers), id, 'Street', 28.6, 77, current_status,
        dispatch_status, 'SUCCEEDED', now(), 500, gen_random_uuid()::text,
        repeat('a', 64)
    FROM (
        SELECT id, 'DELIVERED' AS current_status, 'COMPLETED' AS dispatch_status
        FROM riders, generate_series(1, 5)
        UNION ALL
        SELECT id, 'READY', 'ASSIGNED' FROM riders, generate_series(1, capacity)
        WHERE capacity = 1
    ) AS new_orders;
ANALYZE
"""


# Picks a position in the city.
def random_position() -> tuple[float, float]:
    """Return a random latitude and longitude, evenly spread over the city."""
    distance = CITY_RADIUS_KM * math.sqrt(random.random())
    angle = random.uniform(0, 2 * math.pi)
    return (
        LATITUDE + distance * math.cos(angle) / 111.2,
        LONGITUDE + distance * math.sin(angle) / (111.2 * 0.878),
    )


# Times one operation many times.
async def measure(name: str, operation: Callable[[], Awaitable[object]]) -> None:
    """Run an operation repeatedly and print its latency.

    Args:
        name: Label for the output.
        operation: Function that performs the operation once.
    """
    # The first calls open connections and prepare statements.
    for _ in range(50):
        await operation()
    durations = []
    for _ in range(SAMPLES):
        start = time.perf_counter()
        await operation()
        durations.append((time.perf_counter() - start) * 1000)
    percentiles = statistics.quantiles(durations, n=100)
    p50, p95, p99 = percentiles[49], percentiles[94], percentiles[98]
    print(f"  {name:<34} {p50:7.2f} {p95:7.2f} {p99:7.2f}")


# Runs the real server in a separate process.
@asynccontextmanager
async def running_server(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    """Start Uvicorn, yield a client for it, and stop it.

    Args:
        settings: Settings with the temporary database and Redis keys.
    """
    environment = os.environ | {
        "DATABASE_URL": settings.database_url.get_secret_value(),
        "REDIS_KEY_PREFIX": settings.redis_key_prefix,
        "LOG_LEVEL": "WARNING",
    }
    server = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)),
        env=environment,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORT}") as client:
            async with asyncio.timeout(15):
                while True:
                    try:
                        await client.get("/health/live")
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(0.1)
            yield client
    finally:
        server.terminate()
        async with asyncio.timeout(10):
            await server.wait()


# Creates riders and their orders.
async def fill_database(engine: AsyncEngine, size: int) -> list[uuid.UUID]:
    """Fill an empty database.

    Args:
        engine: Engine connected to the temporary database.
        size: Number of riders.

    Returns:
        The rider IDs.
    """
    async with engine.begin() as connection:
        for statement in FILL_DATABASE.format(size=size).split(";"):
            await connection.execute(text(statement))
        return list(await connection.scalars(text("SELECT id FROM riders")))


# Measures everything for one number of riders.
async def run(settings: Settings, size: int) -> None:
    """Prepare data, measure each operation and remove the Redis keys.

    Args:
        settings: Settings with the temporary database and Redis keys.
        size: Number of riders.
    """
    geo_key = f"{settings.redis_key_prefix}:riders:geo"
    last_seen_key = f"{settings.redis_key_prefix}:riders:last_seen"
    engine = create_postgres_engine(settings)
    redis = create_redis_client(settings)
    try:
        rider_ids = await fill_database(engine, size)
        async with create_session_factory(engine)() as session:
            service = create_rider_location_service(settings, session, redis)
            actors = [Actor(rider_id, ActorRole.RIDER) for rider_id in rider_ids]

            # Stores a random rider's position as the API does.
            async def update() -> None:
                """Send one update through the service."""
                actor = random.choice(actors)
                await service.update_location(actor, actor.id, *random_position())

            async with redis.pipeline(transaction=False) as pipeline:
                now, _ = await redis.time()
                for rider_id in rider_ids:
                    latitude, longitude = random_position()
                    pipeline.geoadd(geo_key, [longitude, latitude, str(rider_id)])
                    pipeline.zadd(last_seen_key, {str(rider_id): now * 1000})
                await pipeline.execute()

            nearby = await redis.geosearch(
                geo_key, longitude=LONGITUDE, latitude=LATITUDE, radius=3, unit="km"
            )
            suitable = await service.find_nearby_riders(LATITUDE, LONGITUDE, limit=10)
            print(
                f"\n{size:,} riders, {len(nearby)} within 3 km "
                f"(search returned {len(suitable)})"
            )
            print(f"  {'milliseconds':<34} {'p50':>7} {'p95':>7} {'p99':>7}")

            await measure("Redis PING (network only)", redis.ping)
            # Searches first: updates move riders away from the printed dataset.
            await measure(
                "Redis GEOSEARCH, nearest 40",
                lambda: redis.geosearch(
                    geo_key,
                    longitude=LONGITUDE,
                    latitude=LATITUDE,
                    radius=3,
                    unit="km",
                    sort="ASC",
                    count=40,
                    withdist=True,
                    withcoord=True,
                ),
            )
            await measure(
                "Complete search (Redis + SQL)",
                lambda: service.find_nearby_riders(LATITUDE, LONGITUDE, limit=10),
            )
            await measure(
                "Redis GEOADD",
                lambda: redis.geoadd(
                    geo_key,
                    [LONGITUDE + 0.1, LATITUDE + 0.1, str(rider_ids[0])],
                ),
            )
            await measure("Location update (script)", update)

        tokens = {
            actor.id: create_access_token(actor, settings.jwt_secret, 3600, time.time())
            for actor in actors[:100]
        }
        async with running_server(settings) as client:
            # Sends a random rider's position over HTTP.
            async def post() -> None:
                """Send one update to the running server."""
                rider_id = random.choice(list(tokens))
                latitude, longitude = random_position()
                response = await client.post(
                    f"/api/riders/{rider_id}/location",
                    json={"lat": latitude, "lng": longitude},
                    headers={"Authorization": f"Bearer {tokens[rider_id]}"},
                )
                response.raise_for_status()

            await measure(
                "HTTP health/live (HTTP only)", lambda: client.get("/health/live")
            )
            await measure("HTTP location update", post)
    finally:
        await redis.delete(geo_key, last_seen_key)
        await redis.aclose()
        await engine.dispose()


# Measures every dataset size in a separate temporary database.
def main() -> None:
    """Run the whole benchmark."""
    print(f"{SAMPLES} samples per line, one request at a time")
    for size in DATASET_SIZES:
        # The same positions in every run, so that runs can be compared.
        random.seed(size)
        with temporary_database() as url:
            command.upgrade(alembic_config(url), "head")
            settings = Settings(
                database_url=url.render_as_string(hide_password=False),
                redis_key_prefix=f"tomato-benchmark-{uuid.uuid4().hex}",
                # No rider may become stale while the measurements run.
                rider_inactivity_timeout_seconds=3600,
            )
            asyncio.run(run(settings, size))


if __name__ == "__main__":
    main()
