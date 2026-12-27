"""Handling of requests of the control center."""

import uuid
from collections.abc import Sequence

from app.core.config import Settings
from app.core.pagination import Cursor
from app.models.enums import DispatchStatus, OrderStatus
from app.repositories.demo_sessions import DemoSession
from app.repositories.operations import ActivityKind, ActivityPosition
from app.schemas.operations import (
    ActivityListResponse,
    ActivityResponse,
    DispatchTimingsResponse,
    FleetResponse,
    OperationsOrder,
    OperationsOrderListResponse,
    OperatorSessionResponse,
    OperatorSignInRequest,
    OrderTraceResponse,
    OverviewResponse,
    SystemResponse,
    WorkersResponse,
)
from app.services.operations import OperationsService
from app.services.operator_access import OperatorAccessService
from app.services.system_monitor import SystemMonitor


# Turns requests about one demonstration into calls to its service.
class DemoOperationsController:
    """Handles what a visitor asks about their own demonstration."""

    # Stores the sources and the settings that are shown.
    def __init__(
        self, service: OperationsService, monitor: SystemMonitor, settings: Settings
    ) -> None:
        """Create the controller.

        Args:
            service: Reads the state of a demonstration.
            monitor: Knows the workers, which all demonstrations share.
            settings: Contains the limits that the pages explain.
        """
        self._service = service
        self._monitor = monitor
        self._settings = settings

    # Handles one request for the numbers.
    async def read_overview(self, demo: DemoSession) -> OverviewResponse:
        """Return the state of the demonstration in numbers.

        Args:
            demo: The visitor's session.
        """
        return OverviewResponse.from_overview(await self._service.read_overview(demo))

    # Handles one request for the riders.
    async def read_fleet(self, demo: DemoSession) -> FleetResponse:
        """Return the riders with load and presence.

        Args:
            demo: The visitor's session.
        """
        return FleetResponse.from_fleet(
            await self._service.read_fleet(demo),
            self._settings.rider_inactivity_timeout_seconds,
            self._settings.rider_search_radius_km,
        )

    # Handles one request for the table of orders.
    async def list_orders(
        self,
        demo: DemoSession,
        statuses: Sequence[OrderStatus],
        dispatch_statuses: Sequence[DispatchStatus],
        cursor: str | None,
        limit: int,
    ) -> OperationsOrderListResponse:
        """Return one page of the orders.

        Args:
            demo: The visitor's session.
            statuses: Statuses of the food to include; empty for all.
            dispatch_statuses: Statuses of the search to include; empty for all.
            cursor: ``next_cursor`` of the previous page, or None.
            limit: Most orders on the page.
        """
        after = Cursor.decode(cursor) if cursor is not None else None
        orders, end = await self._service.list_orders(
            demo, statuses, dispatch_statuses, after, limit
        )
        return OperationsOrderListResponse(
            orders=[OperationsOrder.from_order(order) for order in orders],
            next_cursor=end.encode() if end else None,
        )

    # Handles one request for the details of an order.
    async def trace_order(
        self, demo: DemoSession, order_id: uuid.UUID
    ) -> OrderTraceResponse:
        """Return an order with everything that has happened to it.

        Args:
            demo: The visitor's session.
            order_id: Order from the URL.
        """
        return OrderTraceResponse.from_trace(
            await self._service.trace_order(demo, order_id)
        )

    # Handles one request for the timeline.
    async def list_activity(
        self,
        demo: DemoSession,
        kinds: Sequence[ActivityKind],
        order_id: uuid.UUID | None,
        cursor: str | None,
        limit: int,
    ) -> ActivityListResponse:
        """Return one page of the timeline.

        Args:
            demo: The visitor's session.
            kinds: Kinds to include; empty for all.
            order_id: Only this order, or None for all.
            cursor: ``next_cursor`` of the previous page, or None.
            limit: Most entries on the page.
        """
        after = ActivityPosition.decode(cursor) if cursor is not None else None
        entries, end = await self._service.list_activity(
            demo, kinds, order_id, after, limit
        )
        return ActivityListResponse(
            entries=[ActivityResponse.from_activity(entry) for entry in entries],
            next_cursor=end.encode() if end else None,
        )

    # Handles one request for the durations.
    async def read_timings(self, demo: DemoSession) -> DispatchTimingsResponse:
        """Return how long the steps of the newest orders took.

        Args:
            demo: The visitor's session.
        """
        return DispatchTimingsResponse.from_timings(
            await self._service.read_timings(demo)
        )

    # Handles one request for the workers.
    async def read_workers(self) -> WorkersResponse:
        """Return whether the background workers work."""
        return WorkersResponse.from_reading(
            await self._monitor.read_workers(),
            self._settings.worker_heartbeat_ttl_seconds,
        )


# Turns requests of operators into calls to the services.
class OperatorController:
    """Handles the sign-in of operators and their questions."""

    # Stores the services.
    def __init__(
        self, access: OperatorAccessService, monitor: SystemMonitor, settings: Settings
    ) -> None:
        """Create the controller.

        Args:
            access: Checks the operator code.
            monitor: Reads workers and queues.
            settings: Contains the lifetime of a session.
        """
        self._access = access
        self._monitor = monitor
        self._settings = settings

    # Handles one attempt to sign in.
    async def sign_in(
        self, request: OperatorSignInRequest, client: str
    ) -> tuple[str, OperatorSessionResponse]:
        """Check the code.

        Args:
            request: Validated request body.
            client: Network address of the caller.

        Returns:
            The value for the cookie, and the response body.
        """
        token = await self._access.sign_in(request.access_code, client)
        return token, OperatorSessionResponse(
            expires_in_seconds=self._settings.operations_session_lifetime_seconds
        )

    # Handles one request for the whole system.
    async def read_system(self) -> SystemResponse:
        """Return the workers and queues of everybody. Only call it for operators."""
        return SystemResponse.from_readings(
            await self._monitor.read_workers(),
            await self._monitor.read_queues(),
            self._settings.worker_heartbeat_ttl_seconds,
        )
