"""Try the payment webhook by hand during development.

Run from the project root while the backend is running:

    uv run python -m scripts.payment_webhook_demo create-order
    uv run python -m scripts.payment_webhook_demo send ORDER_ID

No real payment is involved. The script only imitates the payment sender.
"""

import argparse
import asyncio
import json
import sys
import time
import uuid
from decimal import Decimal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.webhook_security import compute_signature
from app.db.postgres import create_postgres_engine
from app.models import Customer, Order, Restaurant


# Adds an unpaid order that can be paid for with the send command.
async def create_order(settings: Settings) -> uuid.UUID:
    """Save a demo customer, restaurant and order for 500.00.

    Args:
        settings: Settings with the database URL.

    Returns:
        ID of the new order.
    """
    engine = create_postgres_engine(settings)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            order = Order(
                customer=Customer(name="Demo Customer"),
                restaurant=Restaurant(
                    name="Demo Restaurant",
                    address="Demo address",
                    latitude=28.61,
                    longitude=77.21,
                ),
                delivery_address="Demo address",
                delivery_latitude=28.62,
                delivery_longitude=77.22,
                total_amount=Decimal("500.00"),
                idempotency_key=str(uuid.uuid4()),
                request_fingerprint="0" * 64,
            )
            session.add(order)
            await session.commit()
            return order.id
    finally:
        await engine.dispose()


# Imitates the payment sender.
def send_event(settings: Settings, arguments: argparse.Namespace) -> httpx.Response:
    """Sign a payment event and send it to the running backend.

    Args:
        settings: Settings with the signing secret.
        arguments: Parsed options of the ``send`` command.

    Returns:
        The backend's response.
    """
    event = {
        "id": arguments.event_id,
        "type": "payment.succeeded",
        "data": {"order_id": arguments.order_id, "amount": arguments.amount},
    }
    # Encode once and use the same bytes for signing and sending. Encoding a
    # second time could change the spacing and break the signature.
    raw_body = json.dumps(event).encode()
    timestamp = str(int(time.time()))
    signature = compute_signature(settings.payment_webhook_secret, timestamp, raw_body)
    if arguments.bad_signature:
        signature = "0" * 64

    return httpx.post(
        f"{arguments.url}/api/payments/webhook",
        content=raw_body,
        headers={
            "Content-Type": "application/json",
            "X-Signature": f"t={timestamp},v1={signature}",
        },
    )


# Defines the command line options.
def parse_arguments() -> argparse.Namespace:
    """Read the command and its options.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Try the payment webhook by hand")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create-order", help="save an unpaid demo order")
    send = commands.add_parser("send", help="send a signed payment event")
    send.add_argument("order_id")
    send.add_argument("--amount", type=float, default=500)
    send.add_argument("--event-id", default="demo_event_1", help="reuse it to retry")
    send.add_argument("--bad-signature", action="store_true")
    send.add_argument("--url", default="http://localhost:8000")
    return parser.parse_args()


# Runs the chosen command.
def main() -> None:
    """Run the script, refusing to touch a production system."""
    arguments = parse_arguments()
    settings = get_settings()
    if settings.app_env == "production":
        sys.exit("Refusing to run: APP_ENV is production")

    if arguments.command == "create-order":
        print(asyncio.run(create_order(settings)))
    else:
        response = send_event(settings, arguments)
        print(response.status_code, response.text)


if __name__ == "__main__":
    main()
