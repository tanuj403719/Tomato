"""Starts refunds again whose automatic attempts have all failed.

Without options, it only shows them:

    uv run python -m app.commands.retry_refunds
    uv run python -m app.commands.retry_refunds --apply

A refund fails for good when the payment system refused it many times in a row. Find out
why, and repair that first. Then this command makes the refunds due again. The dispatch
worker does the rest, with the same idempotency key as before, so nobody gets the money
twice. It can run while the system is working.
"""

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.postgres import create_postgres_engine, create_session_factory
from app.repositories.orders import OrderRepository
from app.repositories.refunds import RefundRepository

_DEFAULT_LIMIT = 100


# Describes a refund that needs a person.
@dataclass(frozen=True)
class FailedRefund:
    """What a person has to know about a refund.

    Attributes:
        order_id: The cancelled order.
        amount: How much money must go back, as text.
        failed_at: When the last attempt failed, as text.
        last_error: Short reason of the last failure.
        is_restarted: Whether this command has started it again.
    """

    order_id: str
    amount: str
    failed_at: str
    last_error: str
    is_restarted: bool = False


# Reads the options.
def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    """Return the options of the command line.

    Args:
        arguments: Options to read. By default, those of this program.
    """
    parser = argparse.ArgumentParser(
        prog="python -m app.commands.retry_refunds",
        description="Start failed refunds again.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="really start them; without it, the command only shows them",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=_DEFAULT_LIMIT,
        help=f"most refunds in one run (default: {_DEFAULT_LIMIT})",
    )
    options = parser.parse_args(arguments)
    if options.limit < 1:
        parser.error("--limit must be at least 1")
    return options


# Finds the refunds, and starts them again if that is wanted.
async def retry_refunds(
    settings: Settings, limit: int, *, is_applied: bool
) -> list[FailedRefund]:
    """Connect to PostgreSQL, and look at the failed refunds.

    Each refund gets a transaction of its own, so a problem with one of them does not
    stop the others.

    Args:
        settings: Application settings.
        limit: Most refunds in this run.
        is_applied: Whether to start them again.

    Returns:
        The refunds that were found, the oldest failure first.
    """
    engine = create_postgres_engine(settings)
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session:
            failed = await RefundRepository(session).find_failed(limit)
        results = []
        for refund in failed:
            is_restarted = False
            if is_applied:
                async with sessions.begin() as session:
                    # The order first, as everywhere else.
                    order = await OrderRepository(session).lock_order(refund.order_id)
                    is_restarted = await RefundRepository(session).restart(
                        order, refund.id
                    )
            results.append(
                FailedRefund(
                    order_id=str(refund.order_id),
                    amount=f"{refund.amount:.2f}",
                    failed_at=refund.failed_at.isoformat(timespec="seconds"),
                    last_error=refund.last_error or "unknown",
                    is_restarted=is_restarted,
                )
            )
        return results
    finally:
        await engine.dispose()


# Writes the result for a person.
def describe(refunds: Sequence[FailedRefund], *, is_applied: bool) -> str:
    """Turn the refunds into some lines of text.

    Args:
        refunds: The refunds that were found.
        is_applied: Whether they were started again.
    """
    if not refunds:
        return "No failed refunds."
    lines = [f"Failed refunds: {len(refunds)}"]
    for refund in refunds:
        state = " -> started again" if refund.is_restarted else ""
        lines.append(
            f"  order {refund.order_id}: {refund.amount}, failed at "
            f"{refund.failed_at} ({refund.last_error}){state}"
        )
    if not is_applied:
        lines.append("Nothing was changed. Add --apply to start them again.")
    return "\n".join(lines)


# Starts the program.
def main() -> None:
    """Read the options, do the work, and print the result."""
    options = parse_arguments()
    settings = get_settings()
    configure_logging(settings.log_level)
    refunds = asyncio.run(
        retry_refunds(settings, options.limit, is_applied=options.apply)
    )
    print(describe(refunds, is_applied=options.apply))


if __name__ == "__main__":
    main()
