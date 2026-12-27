"""Rules for the sign-in of operators."""

import hmac
import logging
import time

from pydantic import SecretStr

from app.core.config import Settings
from app.core.security import create_operator_token
from app.exceptions.operations import InvalidOperatorCodeError, OperatorRateLimitError
from app.repositories.attempts import AttemptRepository

logger = logging.getLogger(__name__)


# Lets operators in who know their code.
class OperatorAccessService:
    """Exchanges the operator code for a signed proof that expires.

    Operators see the queues of the whole system. Therefore, they have a code of their
    own. Nothing that belongs to a demonstration helps: neither its access code, nor its
    cookie, nor the token of a customer, restaurant or rider.
    """

    # Stores the code, the limits and the counter.
    def __init__(self, settings: Settings, attempts: AttemptRepository) -> None:
        """Create the service.

        Args:
            settings: Operator code, limits and signing secret.
            attempts: Counts the attempts of each network address.
        """
        self._settings = settings
        self._attempts = attempts

    # Handles one attempt to sign in.
    async def sign_in(self, access_code: SecretStr, client: str) -> str:
        """Compare the code and issue the proof.

        If Redis cannot count the attempt, nobody gets in. Otherwise, an outage would be
        an invitation to try all codes. Only wrong codes count in the end.

        Args:
            access_code: Code that was entered.
            client: Network address of the caller.

        Returns:
            The value for the cookie.

        Raises:
            OperatorRateLimitError: After too many wrong codes, even with the right one.
            InvalidOperatorCodeError: If the code is wrong.
        """
        attempts, wait = await self._attempts.count(
            client, self._settings.operations_attempt_window_seconds
        )
        if attempts > self._settings.operations_max_attempts:
            logger.warning("Operator access blocked after too many attempts")
            raise OperatorRateLimitError(
                "Too many attempts. Please wait a while.", wait
            )
        expected = self._settings.operations_access_code
        # compare_digest takes equally long for every wrong code, so the time does not
        # reveal how much of a guess was right.
        if not hmac.compare_digest(
            access_code.get_secret_value().encode(),
            expected.get_secret_value().encode(),
        ):
            logger.warning("Operator access refused: wrong code")
            raise InvalidOperatorCodeError
        await self._attempts.forgive(client)
        logger.info("Operator signed in")
        return create_operator_token(
            self._settings.jwt_secret,
            expected,
            self._settings.operations_session_lifetime_seconds,
            time.time(),
        )
