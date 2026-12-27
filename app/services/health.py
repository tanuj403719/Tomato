"""Readiness checks for infrastructure dependencies."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.schemas.system import DependencyStatus, DependencyStatuses, HealthResponse

logger = logging.getLogger(__name__)

# A function that takes no arguments, can be awaited, and raises on failure.
HealthCheck = Callable[[], Awaitable[None]]


# Determines whether the application's dependencies are usable.
class HealthService:
    """Checks PostgreSQL and Redis within a bounded time.

    The checks are passed in rather than created here, so tests can supply
    fake ones without needing real databases.
    """

    # Stores the checks to run and their time limit.
    def __init__(
        self,
        postgres_check: HealthCheck,
        redis_check: HealthCheck,
        timeout_seconds: float,
    ) -> None:
        """Create the service.

        Args:
            postgres_check: Function that raises if PostgreSQL is unusable.
            redis_check: Function that raises if Redis is unusable.
            timeout_seconds: Longest time each check may take.
        """
        self._postgres_check = postgres_check
        self._redis_check = redis_check
        self._timeout_seconds = timeout_seconds

    # Checks all dependencies and combines the results.
    async def check_readiness(self) -> HealthResponse:
        """Check every dependency.

        Returns:
            The overall status and the status of each dependency.
        """
        # Run both checks at once, so the total wait is that of the slowest
        # check rather than the sum of both.
        postgres, redis = await asyncio.gather(
            self._check("postgres", self._postgres_check),
            self._check("redis", self._redis_check),
        )
        all_up = postgres == redis == DependencyStatus.UP
        return HealthResponse(
            status="healthy" if all_up else "unhealthy",
            dependencies=DependencyStatuses(postgres=postgres, redis=redis),
        )

    # Runs one check and converts any failure into a status.
    async def _check(self, name: str, check: HealthCheck) -> DependencyStatus:
        """Run one dependency check.

        Args:
            name: Dependency name used in logs.
            check: The check to run.

        Returns:
            ``UP`` if the check finished in time, otherwise ``DOWN``.
        """
        try:
            async with asyncio.timeout(self._timeout_seconds):
                await check()
        # Catching everything is deliberate: whatever the reason, a failed
        # check means "down" and must not crash the health endpoint.
        except Exception as error:  # noqa: BLE001
            # Log only the error type. The message may contain host names,
            # user names or other connection details.
            logger.warning(
                "Dependency check failed",
                extra={"dependency": name, "error_type": type(error).__name__},
            )
            return DependencyStatus.DOWN
        return DependencyStatus.UP
