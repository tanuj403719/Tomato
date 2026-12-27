"""People who look at the Dispatch Control Center while others order and deliver.

Each viewer has a demonstration of their own, in which a few orders have been delivered.
Their browser shows the overview page and asks what this page asks, again and again. One
operator looks at the numbers of the whole system. So a load test can tell whether
watching slows down the work.
"""

import asyncio
import random
import secrets
import time
import uuid
from collections.abc import Sequence
from typing import Any

import httpx

from app.core.config import Settings
from app.dependencies.demo import SESSION_COOKIE
from app.dependencies.operations import OPERATOR_COOKIE
from load_testing.api import Api
from load_testing.environment import LoadTestError
from load_testing.seeding import SEED_PREFIX

# Orders that are delivered in every demonstration before the test.
_DELIVERIES = 3
_PREPARATION_SECONDS = 60

# What the overview page asks: pause in seconds, and the questions that go out at the
# same moment. The website defines them in
# frontend/src/features/operations/useOperations.ts and OperationsOverviewPage.tsx.
_ACTIVE = "&".join(
    f"status={status}" for status in ("PLACED", "ACCEPTED", "READY", "PICKED_UP")
)
_OWN = "/api/demo/operations"
OVERVIEW_PAGE = (
    (
        5,
        (
            (f"{_OWN}/overview", ""),
            (f"{_OWN}/riders", ""),
            (f"{_OWN}/orders", f"?{_ACTIVE}&limit=50"),
            (f"{_OWN}/activity", "?limit=8"),
        ),
    ),
    (10, ((f"{_OWN}/workers", ""),)),
)
OPERATOR_VIEW = ((10, (("/api/operations/system", ""),)),)


# Opens the doors for the viewers.
def create_viewer_settings(number: int) -> dict[str, Any]:
    """Return settings with which the viewers can start their demonstrations.

    The codes are new every time and never leave this process and its children.

    Args:
        number: Number of viewers.
    """
    return {
        "demo_mode_enabled": True,
        "demo_access_code": secrets.token_urlsafe(24),
        "demo_max_active_sessions": number,
        "demo_max_new_sessions_per_hour": number,
        "demo_max_attempts": number,
        "operations_mode_enabled": True,
        "operations_access_code": secrets.token_urlsafe(24),
        # The load generator talks plain HTTP on this computer.
        "demo_cookie_secure": False,
        "operations_cookie_secure": False,
    }


# Imitates the open browsers.
class Viewers:
    """Open control centers, each with a demonstration of its own, and one operator."""

    # Stores the plan.
    def __init__(
        self,
        api: Api,
        base_url: str,
        settings: Settings,
        number: int,
        *,
        seed: int = 1,
        speed: float = 1,
    ) -> None:
        """Create the viewers. Nothing is sent before ``prepare``.

        Args:
            api: Sends the questions and records how long the answers take.
            base_url: Address of the API.
            settings: Settings of the API, with ``create_viewer_settings``.
            number: Number of viewers. Without any, there is no operator either.
            seed: Start of the random numbers.
            speed: Shortens all pauses by this factor. Only for tests of this class.
        """
        self._api = api
        self._settings = settings
        self._number = number
        self._chance = random.Random(seed)
        self._speed = speed
        self._base_url = base_url
        self._browsers: list[httpx.AsyncClient] = []
        self._tasks: list[asyncio.Task[None]] = []

    # Lets everybody come in.
    async def prepare(self) -> None:
        """Start all demonstrations and deliver a few orders in each.

        Everything goes through the API, so the timelines contain real entries.

        Raises:
            LoadTestError: If the API refuses something, for example because it is an
                older version without demonstrations.
        """
        try:
            async with asyncio.timeout(_PREPARATION_SECONDS):
                await asyncio.gather(*(self._open_demo() for _ in range(self._number)))
        except (httpx.HTTPError, TimeoutError) as error:
            raise LoadTestError(f"The viewers cannot start: {error!r}") from error

    # Starts asking.
    async def start(self) -> None:
        """Open the overview page in every browser, and the view of the operator."""
        for browser in self._browsers:
            self._open_page(OVERVIEW_PAGE, SESSION_COOKIE, browser)
        if not self._number:
            return
        operator = self._create_browser()
        code = self._settings.operations_access_code
        assert code is not None
        await self._send(
            operator,
            "POST",
            "/api/operations/session",
            json={"access_code": code.get_secret_value()},
        )
        self._open_page(OPERATOR_VIEW, OPERATOR_COOKIE, operator)
        await operator.aclose()

    # Closes everything.
    async def stop(self) -> None:
        """Stop asking and end the demonstrations. This also removes them from Redis."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for browser in self._browsers:
            # At the end of a failure test, the API may already be gone.
            try:
                await self._send(browser, "DELETE", "/api/demo/session")
            except httpx.HTTPError:
                pass
            await browser.aclose()
        self._browsers.clear()

    # Creates a browser without cookies.
    def _create_browser(self) -> httpx.AsyncClient:
        """Return a client that behaves like the website."""
        return httpx.AsyncClient(
            base_url=self._base_url, headers={"X-Demo-Request": "1"}, timeout=10
        )

    # Sends a request of the preparation, which is not part of the results.
    async def _send(
        self,
        browser: httpx.AsyncClient,
        method: str,
        path: str,
        token: str | None = None,
        **options: Any,
    ) -> Any:
        """Return the content of a successful answer.

        Args:
            browser: Who asks.
            method: HTTP method.
            path: Path of the request.
            token: Token of a customer, restaurant or rider.
            **options: Further options of HTTPX, such as ``json``.
        """
        headers = options.pop("headers", {})
        if token is not None:
            headers |= {"Authorization": f"Bearer {token}"}
        answer = await browser.request(method, path, headers=headers, **options)
        answer.raise_for_status()
        return answer.json() if answer.content else None

    # Starts one demonstration.
    async def _open_demo(self) -> None:
        """Enter the code, bring a rider online, and deliver some orders."""
        browser = self._create_browser()
        self._browsers.append(browser)
        code = self._settings.demo_access_code
        assert code is not None
        demo = await self._send(
            browser,
            "POST",
            "/api/demo/session",
            json={"access_code": code.get_secret_value()},
        )
        found = await self._send(browser, "GET", "/api/demo/restaurants")
        [place] = [
            {"lat": item["latitude"], "lng": item["longitude"]}
            for item in found["restaurants"]
            if item["id"] == demo["restaurants"][0]["id"]
        ]
        rider = demo["riders"][0]
        await self._send(
            browser,
            "POST",
            f"/api/riders/{rider['id']}/location",
            rider["token"],
            json=place,
        )
        await asyncio.gather(
            *(self._deliver_order(browser, demo, place) for _ in range(_DELIVERIES))
        )

    # Plays one delivery.
    async def _deliver_order(
        self, browser: httpx.AsyncClient, demo: dict[str, Any], place: dict[str, float]
    ) -> None:
        """Bring an order from the customer's click to the door.

        Args:
            browser: Browser with the demonstration.
            demo: IDs and tokens of its people.
            place: Where the restaurant is. The customer lives next door.
        """
        customer, restaurant = demo["customers"][0], demo["restaurants"][0]
        rider = demo["riders"][0]
        order = await self._send(
            browser,
            "POST",
            "/api/orders",
            customer["token"],
            json={
                "restaurant_id": restaurant["id"],
                "delivery_address": "3 Load Street",
                "delivery_location": place,
                "total": 100,
            },
            # Such keys mark orders that do not belong to the measured workload.
            headers={"Idempotency-Key": f"{SEED_PREFIX}{uuid.uuid4()}"},
        )
        status_path = f"/api/orders/{order['id']}/status"
        await self._send(
            browser,
            "POST",
            f"/api/demo/orders/{order['id']}/payment",
            customer["token"],
        )
        for status in ("ACCEPTED", "READY"):
            await self._send(
                browser,
                "POST",
                status_path,
                restaurant["token"],
                json={"status": status},
            )
        offers_path = f"/api/riders/{rider['id']}/offers"
        offer_id = None
        while offer_id is None:
            await asyncio.sleep(0.1)
            for offer in await self._send(browser, "GET", offers_path, rider["token"]):
                if offer["order_id"] == order["id"]:
                    offer_id = offer["offer_id"]
        await self._send(
            browser, "POST", f"{offers_path}/{offer_id}/accept", rider["token"]
        )
        for status in ("PICKED_UP", "DELIVERED"):
            await self._send(
                browser, "POST", status_path, rider["token"], json={"status": status}
            )

    # Opens a page of the control center.
    def _open_page(
        self,
        page: Sequence[tuple[float, Sequence[tuple[str, str]]]],
        cookie: str,
        browser: httpx.AsyncClient,
    ) -> None:
        """Ask the questions of a page until ``stop``.

        Args:
            page: Pauses and questions.
            cookie: Name of the cookie that proves who is asking.
            browser: Has this cookie.
        """
        header = f"Cookie: {cookie}={browser.cookies[cookie]}\r\n".encode()
        for seconds, questions in page:
            # People do not open their pages at the same moment.
            delay = self._chance.uniform(0, seconds)
            self._tasks.append(
                asyncio.create_task(self._repeat(seconds, delay, questions, header))
            )

    # Imitates the timer of the website.
    async def _repeat(
        self,
        seconds: float,
        delay: float,
        questions: Sequence[tuple[str, str]],
        header: bytes,
    ) -> None:
        """Send questions at the same moment, wait, and start again.

        Args:
            seconds: Time between two rounds.
            delay: Time until the first round.
            questions: Path and query of each question.
            header: Line with the cookie.
        """
        await asyncio.sleep(delay / self._speed)
        while True:
            started_at = time.monotonic()
            await asyncio.gather(
                *(
                    self._api.call(f"GET {path}", "GET", path + query, headers=header)
                    for path, query in questions
                )
            )
            used = time.monotonic() - started_at
            await asyncio.sleep(max(0, seconds / self._speed - used))
