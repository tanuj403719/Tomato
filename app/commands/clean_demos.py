"""Removes demonstrations that ended some days ago from PostgreSQL.

Without options, it only shows what it would delete:

    uv run python -m app.commands.clean_demos
    uv run python -m app.commands.clean_demos --apply

It can run while the system is working.
"""

import argparse
import asyncio
from collections.abc import Sequence
from datetime import timedelta

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.postgres import create_postgres_engine, create_session_factory
from app.services.demo_cleanup import CleanupResult, DemoCleanupService

# One run is limited, so it cannot keep the database busy for hours. Whoever has more
# old sessions starts it again.
_DEFAULT_LIMIT = 200


# Reads the options.
def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Return the options of the command line.

    Args:
        arguments: Options to read. By default, those of this program.
    """
    parser = argparse.ArgumentParser(
        prog="python -m app.commands.clean_demos",
        description="Delete demonstrations that ended some days ago.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="really delete; without it, the command only shows what it would do",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=_DEFAULT_LIMIT,
        help=f"most sessions in one run (default: {_DEFAULT_LIMIT})",
    )
    options = parser.parse_args(arguments)
    if options.limit < 1:
        parser.error("--limit must be at least 1")
    return options


# Writes the result for a person.
def describe(result: CleanupResult, *, is_applied: bool) -> str:
    """Turn a result into some lines of text.

    Args:
        result: What has happened, or would happen.
        is_applied: Whether something was really deleted.
    """
    sessions = result.records.get("demo_sessions", 0)
    lines = [f"{'Deleted' if is_applied else 'Would delete'}: {sessions} demo sessions"]
    if sessions:
        lines += [f"  {table}: {count}" for table, count in result.records.items()]
    if result.waiting:
        lines.append(
            f"Kept: {result.waiting} old sessions with unfinished work. "
            "Do the publisher and the dispatch worker run? Has a refund failed? See "
            "python -m app.commands.retry_refunds."
        )
    if result.refused:
        lines.append(
            f"Kept: {len(result.refused)} sessions to which other records point: "
            + ", ".join(str(session_id) for session_id in result.refused)
        )
    if sessions and not is_applied:
        lines.append("Nothing was changed. Add --apply to delete.")
    return "\n".join(lines)


# Runs the cleanup once.
async def clean_demos(
    settings: Settings, limit: int, *, is_applied: bool
) -> CleanupResult:
    """Connect to PostgreSQL, and delete or count old demonstrations.

    Args:
        settings: Application settings.
        limit: Most sessions in this run.
        is_applied: Whether to really delete.

    Returns:
        What has happened, or would happen.
    """
    engine = create_postgres_engine(settings)
    try:
        service = DemoCleanupService(
            create_session_factory(engine),
            timedelta(days=settings.demo_retention_days),
        )
        return await (service.run(limit) if is_applied else service.preview(limit))
    finally:
        await engine.dispose()


# Starts the program.
def main() -> None:
    """Read the options, do the work, and print the result."""
    options = parse_arguments()
    settings = get_settings()
    configure_logging(settings.log_level)
    result = asyncio.run(clean_demos(settings, options.limit, is_applied=options.apply))
    print(describe(result, is_applied=options.apply))


if __name__ == "__main__":
    main()
