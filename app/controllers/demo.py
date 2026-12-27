"""Handling of requests of the demonstration."""

import uuid

from app.controllers.orders import OrderController
from app.controllers.payments import PaymentController
from app.core.config import Settings
from app.core.security import Actor
from app.repositories.demo_sessions import DemoSession
from app.schemas.common import Location
from app.schemas.demo import (
    DemoCustomer,
    DemoRestaurant,
    DemoRider,
    DemoSessionResponse,
    RestaurantListResponse,
    RestaurantResponse,
    StartDemoRequest,
)
from app.schemas.orders import OrderResponse
from app.services.demo_payments import DemoPaymentService
from app.services.demo_sessions import DemoSessionService


# Turns requests about a demo session into calls to its service.
class DemoSessionController:
    """Handles requests to start, read and end a demonstration."""

    # Stores the service and the demonstration area.
    def __init__(self, service: DemoSessionService, settings: Settings) -> None:
        """Create the controller.

        Args:
            service: Service that manages the sessions.
            settings: Contains the centre of the demonstration area.
        """
        self._service = service
        self._location = Location(
            lat=settings.demo_latitude, lng=settings.demo_longitude
        )

    # Handles one request to start a demonstration.
    async def start(
        self, current_secret: str | None, request: StartDemoRequest, client: str
    ) -> tuple[str, DemoSessionResponse, bool]:
        """Start a session or continue the current one.

        Args:
            current_secret: Value of the visitor's cookie, or None.
            request: Validated request body.
            client: The visitor's network address.

        Returns:
            The value for the cookie, the response body, and whether the session is
            new.
        """
        secret, session, created = await self._service.start(
            current_secret, request.access_code, client
        )
        return secret, await self.describe(session), created

    # Handles one request to end a demonstration.
    async def end(self, secret: str | None) -> None:
        """End the visitor's session, if there is one.

        Args:
            secret: Value of the visitor's cookie, or None.
        """
        if secret is not None:
            await self._service.end(secret)

    # Handles one request for the restaurants of a session.
    async def list_restaurants(self, session: DemoSession) -> RestaurantListResponse:
        """Return where the visitor can order.

        Args:
            session: The visitor's session.

        Returns:
            The response body.
        """
        return RestaurantListResponse(
            restaurants=[
                RestaurantResponse.from_restaurant(restaurant)
                for restaurant in await self._service.list_restaurants(session)
            ]
        )

    # Describes a session to the website, with new tokens.
    async def describe(self, session: DemoSession) -> DemoSessionResponse:
        """Build the response for a session.

        Args:
            session: The visitor's session.

        Returns:
            The response body.
        """
        actors = await self._service.list_actors(session)
        # After the queries, so the durations in the response are as exact as possible.
        tokens = self._service.create_tokens(session)
        return DemoSessionResponse(
            id=session.id,
            expires_in_seconds=session.remaining_seconds(),
            tokens_expire_in_seconds=tokens.expires_in_seconds,
            customers=[
                DemoCustomer(
                    id=customer.id,
                    token=tokens.by_actor[customer.id],
                    name=customer.name,
                    address=customer.home_address,
                    location=Location(
                        lat=customer.home_latitude, lng=customer.home_longitude
                    ),
                )
                for customer in actors.customers
            ],
            restaurants=[
                DemoRestaurant(
                    id=restaurant.id,
                    token=tokens.by_actor[restaurant.id],
                    name=restaurant.name,
                )
                for restaurant in actors.restaurants
            ],
            riders=[
                DemoRider(
                    id=rider.id,
                    token=tokens.by_actor[rider.id],
                    name=rider.name,
                    capacity=rider.capacity,
                )
                for rider in actors.riders
            ],
            location=self._location,
        )


# Connects the simulated payment system with the real webhook code.
class DemoPaymentController:
    """Handles requests to simulate a payment."""

    # Stores the sender and the receiver of the event.
    def __init__(
        self,
        service: DemoPaymentService,
        payments: PaymentController,
        orders: OrderController,
    ) -> None:
        """Create the controller.

        Args:
            service: Creates the signed event.
            payments: The existing handler of payment webhooks.
            orders: The existing handler of order requests.
        """
        self._service = service
        self._payments = payments
        self._orders = orders

    # Handles one request to pay for an order.
    async def pay(
        self, demo: DemoSession, customer: Actor, order_id: uuid.UUID
    ) -> OrderResponse:
        """Send a signed payment event to our own webhook code.

        ``handle_webhook`` treats the event like one from outside: it checks the
        signature, the amount and whether the event is a repetition. Calling it
        directly saves a request from the server to itself, and changes nothing else.

        Args:
            demo: The visitor's session.
            customer: The authenticated customer.
            order_id: Order from the URL.

        Returns:
            The order as it is afterwards.
        """
        body, signature = await self._service.create_signed_event(
            demo, customer, order_id
        )
        await self._payments.handle_webhook(body, signature)
        return await self._orders.get_order(customer, order_id)
