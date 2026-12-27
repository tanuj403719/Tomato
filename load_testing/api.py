"""The requests of customers, restaurants, riders and the payment provider."""

import asyncio
import json
import time
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import SecretStr

from app.core.webhook_security import compute_signature
from load_testing.http_client import (
    Connection,
    ConnectionPool,
    EventParser,
    Response,
    build_request,
)
from load_testing.metrics import CONNECTION_ERROR, TIMEOUT, Recorder

CREATE_ORDER = "POST /api/orders"
PAY = "POST /api/payments/webhook"
SET_STATUS = "POST /api/orders/{id}/status"
REJECT = "POST /api/orders/{id}/reject"
SEND_LOCATION = "POST /api/riders/{id}/location"
LIST_OFFERS = "GET /api/riders/{id}/offers"
ACCEPT = "POST /api/riders/{id}/offers/{id}/accept"
GET_ORDER = "GET /api/orders/{id}"
TRACK = "GET /api/orders/{id}/track (until the snapshot)"

REQUEST_TIMEOUT_SECONDS = 10
ORDER_TOTAL = 500


# Describes someone with a token.
@dataclass(frozen=True, slots=True)
class Account:
    """A customer, restaurant or rider who can send requests.

    Attributes:
        id: ID in the database.
        header: Complete ``Authorization`` line.
    """

    id: str
    header: bytes

    # Builds an account from the answer of the evaluator API.
    @classmethod
    def from_credentials(cls, credentials: dict[str, Any]) -> "Account":
        """Create an account.

        Args:
            credentials: ID and token of an actor.
        """
        return cls(
            credentials["id"],
            f"Authorization: Bearer {credentials['token']}\r\n".encode(),
        )


# Sends requests and records how each of them went.
class Api:
    """The public API as its users see it.

    Every method returns the answer, or None after a timeout or a broken connection.

    Attributes:
        in_flight: Requests that are waiting for an answer.
        recorder: Where the results go.
    """

    # Stores the destination and the limits.
    def __init__(
        self,
        base_url: str,
        webhook_secret: SecretStr,
        recorder: Recorder,
        max_in_flight: int,
    ) -> None:
        """Create the client. Nothing is sent.

        Args:
            base_url: Address of the API, already checked.
            webhook_secret: Secret of the payment provider in this environment.
            recorder: Where the results go.
            max_in_flight: Most requests at a time. Streams do not count.
        """
        address = urlsplit(base_url)
        assert address.hostname is not None and address.port is not None
        self.pool = ConnectionPool(address.hostname, address.port)
        self.recorder = recorder
        self.in_flight = 0
        self._webhook_secret = webhook_secret
        self._max_in_flight = max_in_flight
        self._slots = asyncio.Semaphore(max_in_flight)

    # Tells whether another request may start.
    @property
    def has_room(self) -> bool:
        """Return whether the limit of simultaneous requests allows another one."""
        return self.in_flight < self._max_in_flight

    # Sends any request.
    async def call(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        account: Account | None = None,
        headers: bytes = b"",
        body: bytes = b"",
        expected: Collection[int] = (),
    ) -> Response | None:
        """Send a request, wait for the answer and record both.

        Args:
            operation: Name in the report.
            method: HTTP method.
            path: Path of the request.
            account: Who sends it.
            headers: Further complete header lines.
            body: JSON body.
            expected: Statuses such as 409 that are a correct answer here.
        """
        if account is not None:
            headers += account.header
        request = build_request(method, path, headers, body)
        if not self.has_room:
            self.recorder.count("requests delayed by the limit")
        async with self._slots:
            self.in_flight += 1
            # The stage at the start counts, not the one at the end.
            stage = self.recorder.stage
            started_at = time.perf_counter()
            response: Response | None = None
            result: int | str
            try:
                response = await self.pool.request(request, REQUEST_TIMEOUT_SECONDS)
                result = response.status
            except TimeoutError:
                result = TIMEOUT
            except OSError:
                result = CONNECTION_ERROR
            finally:
                self.in_flight -= 1
            duration = (time.perf_counter() - started_at) * 1000
        self.recorder.add_request(stage, operation, result, duration, expected)
        return response

    # Creates actors.
    async def create_actors(
        self, riders: int, restaurants: int, customers: int, near: dict, capacity: int
    ) -> dict[str, list[dict[str, Any]]]:
        """Create test actors through the evaluator API.

        Args:
            riders: Number of riders.
            restaurants: Number of restaurants, within 3 km of ``near``.
            customers: Number of customers.
            near: Middle of the area.
            capacity: Most orders per rider.
        """
        body = json.dumps(
            {
                "riders": riders,
                "restaurants": restaurants,
                "customers": customers,
                "near": near,
                "rider_capacity": capacity,
            }
        ).encode()
        request = build_request("POST", "/api/eval/actors", body=body)
        response = await self.pool.request(request, 60)
        if response.status != 200 and response.status != 201:
            raise RuntimeError(f"Actors not created: HTTP {response.status}")
        return response.json()

    # Places an order.
    async def place_order(
        self,
        customer: Account,
        restaurant: Account,
        place: dict[str, float],
        key: str,
    ) -> Response | None:
        """Create an order as a customer.

        Args:
            customer: Who orders.
            restaurant: Where.
            place: Where to deliver.
            key: Idempotency key. The same key means the same order.
        """
        return await self.call(
            CREATE_ORDER,
            "POST",
            "/api/orders",
            account=customer,
            headers=f"Idempotency-Key: {key}\r\n".encode(),
            body=json.dumps(
                {
                    "restaurant_id": restaurant.id,
                    "delivery_address": "2 Load Street",
                    "delivery_location": place,
                    "total": ORDER_TOTAL,
                }
            ).encode(),
        )

    # Pays for an order.
    async def pay(self, order_id: str) -> Response | None:
        """Send the signed event of the payment provider. No money is involved.

        Args:
            order_id: Order that was paid. The event ID is made from it, so a second
                call is a repetition of the same event.
        """
        body = json.dumps(
            {
                "id": f"load-{order_id}",
                "type": "payment.succeeded",
                "data": {"order_id": order_id, "amount": ORDER_TOTAL},
            }
        ).encode()
        now = str(int(time.time()))
        signature = compute_signature(self._webhook_secret, now, body)
        return await self.call(
            PAY,
            "POST",
            "/api/payments/webhook",
            headers=f"X-Signature: t={now},v1={signature}\r\n".encode(),
            body=body,
        )

    # Moves an order forward.
    async def set_status(
        self,
        account: Account,
        order_id: str,
        status: str,
        expected: Collection[int] = (),
    ) -> Response | None:
        """Ask for a new status.

        Args:
            account: Restaurant or rider.
            order_id: Order to change.
            status: Wanted status.
            expected: Statuses that are a correct answer here.
        """
        return await self.call(
            SET_STATUS,
            "POST",
            f"/api/orders/{order_id}/status",
            account=account,
            body=b'{"status": "%s"}' % status.encode(),
            expected=expected,
        )

    # Says no.
    async def reject(
        self, restaurant: Account, order_id: str, expected: Collection[int] = ()
    ) -> Response | None:
        """Reject a paid order.

        Args:
            restaurant: Restaurant of the order.
            order_id: Order to reject.
            expected: Statuses that are a correct answer here.
        """
        return await self.call(
            REJECT,
            "POST",
            f"/api/orders/{order_id}/reject",
            account=restaurant,
            body=b'{"reason": "KITCHEN_TOO_BUSY"}',
            expected=expected,
        )

    # Reports where a rider is.
    async def send_location(
        self, rider: Account, latitude: float, longitude: float
    ) -> Response | None:
        """Send a location update.

        Args:
            rider: Who moved.
            latitude: Degrees north.
            longitude: Degrees east.
        """
        return await self.call(
            SEND_LOCATION,
            "POST",
            f"/api/riders/{rider.id}/location",
            account=rider,
            body=b'{"lat": %.6f, "lng": %.6f}' % (latitude, longitude),
        )

    # Asks what a rider can accept.
    async def list_offers(self, rider: Account) -> list[dict[str, Any]]:
        """Return the valid offers of a rider. Empty also after a failure.

        Args:
            rider: Who asks.
        """
        response = await self.call(
            LIST_OFFERS, "GET", f"/api/riders/{rider.id}/offers", account=rider
        )
        if response is None or response.status != 200 or response.body == b"[]":
            return []
        return response.json()

    # Accepts an offer.
    async def accept(self, rider: Account, offer_id: str) -> Response | None:
        """Accept an offer. Losing against someone else is an expected answer.

        Args:
            rider: Who accepts.
            offer_id: The offer.
        """
        return await self.call(
            ACCEPT,
            "POST",
            f"/api/riders/{rider.id}/offers/{offer_id}/accept",
            account=rider,
            expected=(409,),
        )

    # Reads an order.
    async def get_order(
        self, account: Account, order_id: str, expected: Collection[int] = ()
    ) -> Response | None:
        """Load an order.

        Args:
            account: Who asks.
            order_id: The order.
            expected: Statuses that are a correct answer here.
        """
        return await self.call(
            GET_ORDER,
            "GET",
            f"/api/orders/{order_id}",
            account=account,
            expected=expected,
        )

    # Opens a stream.
    async def open_stream(
        self,
        customer: Account,
        order_id: str,
        on_event: Callable[[str, Any], None],
        expected: Collection[int] = (),
    ) -> tuple[Connection | None, asyncio.Future[Response] | None]:
        """Follow an order, and measure the time until the snapshot.

        Args:
            customer: Who follows.
            order_id: The order.
            on_event: Receives the name and the data of every event.
            expected: Statuses that are a correct answer here.

        Returns:
            The connection and the future end of the stream, or None twice if there
            is no stream.
        """
        stage = self.recorder.stage
        started_at = time.perf_counter()
        first_event = asyncio.Event()

        # Notices the first event, then passes everything on.
        def handle(name: str, data: Any) -> None:
            """Forward an event.

            Args:
                name: Type of the event.
                data: Its content.
            """
            first_event.set()
            on_event(name, data)

        request = build_request("GET", f"/api/orders/{order_id}/track", customer.header)
        connection = None
        end = None
        result: int | str
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
                connection = await self.pool.open()
                end = connection.send(request, EventParser(handle).feed)
                result = await connection.wait_for_status()
                if result == 200:
                    await first_event.wait()
        except TimeoutError:
            result = TIMEOUT
        except OSError:
            result = CONNECTION_ERROR
        except asyncio.CancelledError:
            if connection is not None:
                connection.close()
            raise
        duration = (time.perf_counter() - started_at) * 1000
        self.recorder.add_request(stage, TRACK, result, duration, expected)
        if result != 200:
            if connection is not None:
                connection.close()
            return None, None
        return connection, end


# Creates a key that no other request has.
def new_key() -> str:
    """Return a new idempotency key."""
    return uuid.uuid4().hex
