"""Try the rider search and the cleanup by hand during development.

Neither has an HTTP endpoint. Run from the project root:

    uv run python -m scripts.nearby_riders search 28.61 77.03
    uv run python -m scripts.nearby_riders cleanup
"""

import argparse
import asyncio

from app.core.config import get_settings
from app.db.postgres import create_postgres_engine, create_session_factory
from app.db.redis import create_redis_client
from app.dependencies.riders import create_rider_location_service


# Defines the command line options.
def parse_arguments() -> argparse.Namespace:
    """Read the command and its options.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Try the rider search by hand")
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search", help="list suitable riders near a point")
    search.add_argument("latitude", type=float)
    search.add_argument("longitude", type=float)
    search.add_argument("--radius", type=float, help="kilometres")
    search.add_argument("--limit", type=int, default=10)
    commands.add_parser("cleanup", help="remove riders who are offline")
    return parser.parse_args()


# Runs the chosen command.
async def main() -> None:
    """Connect to the databases, run one command and disconnect."""
    arguments = parse_arguments()
    settings = get_settings()
    engine = create_postgres_engine(settings)
    redis = create_redis_client(settings)
    try:
        async with create_session_factory(engine)() as session:
            service = create_rider_location_service(settings, session, redis)
            if arguments.command == "cleanup":
                print("Removed:", await service.remove_stale_riders())
                return
            riders = await service.find_nearby_riders(
                arguments.latitude,
                arguments.longitude,
                arguments.radius,
                arguments.limit,
            )
            for rider in riders:
                print(
                    f"{rider.rider_id}  {rider.distance_km:.3f} km  "
                    f"free capacity {rider.free_capacity}"
                )
            print("Suitable riders:", len(riders))
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
