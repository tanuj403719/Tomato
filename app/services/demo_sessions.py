"""Rules for starting, reading and ending demo sessions."""

import hmac
import logging
import secrets
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import Actor, ActorRole, create_access_token
from app.exceptions.demo import (
    DemoFullError,
    DemoRateLimitError,
    InvalidAccessCodeError,
)
from app.models import DemoSessionRecord, Restaurant
from app.repositories.actors import ActorRepository
from app.repositories.demo_scopes import DemoScopeRepository
from app.repositories.demo_sessions import (
    DemoSession,
    DemoSessionRepository,
    ReservationResult,
)
from app.repositories.rider_locations import RiderLocationRepository
from app.schemas.common import Location
from app.services.demo_actors import DemoActors, create_demo_actors

logger = logging.getLogger(__name__)


# Holds the tokens of a session's actors.
@dataclass(frozen=True)
class DemoTokens:
    """New tokens for the ordinary API.

    Attributes:
        by_actor: One token for each customer, restaurant and rider, by their ID. Each
            token works for nobody else.
        expires_in_seconds: How long all of them are valid.
    """

    by_actor: Mapping[uuid.UUID, str]
    expires_in_seconds: int


# Starts and ends demonstrations within strict limits.
class DemoSessionService:
    """Manages demo sessions.

    A demo session is not a user account. It only says which prepared actors a visitor
    may play for a while. In the ordinary API, the tokens count, as for everyone else.

    A session is stored in two places. Redis connects the visitor's cookie with it and
    limits how many there are. PostgreSQL holds the lasting record to which all actors
    and orders belong. A session counts only if both agree, and PostgreSQL alone decides
    whether it is over.
    """

    # Stores what is needed to manage sessions.
    def __init__(
        self,
        settings: Settings,
        database: AsyncSession,
        sessions: DemoSessionRepository,
        scopes: DemoScopeRepository,
        locations: RiderLocationRepository,
        actors: ActorRepository,
    ) -> None:
        """Create the service.

        Args:
            settings: Access code, limits and the demonstration area.
            database: Database session used to control the transactions.
            sessions: Connects cookies with sessions, in Redis.
            scopes: The lasting records, using the same database session.
            locations: Rider positions in Redis.
            actors: Queries for customers, restaurants and riders.
        """
        self._settings = settings
        self._database = database
        self._sessions = sessions
        self._scopes = scopes
        self._locations = locations
        self._actors = actors

    # Starts a demonstration, or continues the visitor's current one.
    async def start(
        self, current_secret: str | None, access_code: SecretStr, client: str
    ) -> tuple[str, DemoSession, bool]:
        """Create a session with three customers, three restaurants and three riders.

        The checks go from cheap to expensive, and the database is used only when all
        of them have passed. A visitor who already has a session keeps it, so clicking
        again creates nothing.

        Args:
            current_secret: Secret from the visitor's cookie, or None.
            access_code: Code the visitor entered.
            client: The visitor's network address.

        Returns:
            The secret, the session, and whether it is new.

        Raises:
            DemoRateLimitError: After too many wrong codes or new sessions.
            InvalidAccessCodeError: If the code is wrong.
            DemoFullError: If too many sessions are running.
        """
        if current_secret is not None:
            current = await self.find(current_secret)
            if current is not None:
                return current_secret, current, False

        await self._check_access(access_code, client)

        # 32 random bytes: impossible to guess.
        secret = secrets.token_urlsafe(32)
        ends_at = await self._reserve(secret)
        try:
            session = await self._create_session(ends_at)
            await self._sessions.save(secret, session)
        except Exception:
            # Otherwise the place would stay taken until the session's end. A record in
            # PostgreSQL may remain. Nobody has a token for it, and it expires.
            await self._sessions.remove(secret)
            raise
        logger.info("Demo session started", extra={"demo_session_id": str(session.id)})
        return secret, session, True

    # Ends a demonstration.
    async def end(self, secret: str) -> None:
        """End a session for good. Repeating it changes nothing.

        From the commit in PostgreSQL on, its tokens are refused, and no offer or
        assignment is created any more. The actors and orders stay in the database as
        they are. Nothing pretends that an open order was delivered or cancelled.

        PostgreSQL comes first. If Redis fails afterwards, the session is over in any
        case, and what is left in Redis expires by itself.

        Args:
            secret: Secret from the visitor's cookie.
        """
        session = await self._sessions.find(secret)
        if session is None:
            return
        async with self._database.begin():
            await self._scopes.end(session.id)
        await self._sessions.remove(secret)
        await self._locations.for_scope(session.id).remove_all()
        logger.info("Demo session ended", extra={"demo_session_id": str(session.id)})

    # Finds the visitor's session.
    async def find(self, secret: str) -> DemoSession | None:
        """Return the session of a cookie.

        Sessions from before the isolation of demonstrations have no record in
        PostgreSQL. They count as ended: their actors belong to nobody, and which ones
        belong together is not guessed. The visitor simply starts a new session.

        Args:
            secret: Value of the cookie.

        Returns:
            The session, or None if there is none or it has ended.
        """
        session = await self._sessions.find(secret)
        if session is None:
            return None
        async with self._database.begin():
            active = await self._scopes.find_active({session.id})
        if not active:
            # Gives its place to somebody else.
            await self._sessions.remove(secret)
            return None
        return session

    # Issues new tokens for a session.
    def create_tokens(self, session: DemoSession) -> DemoTokens:
        """Create one token for each actor of a session.

        Every token carries the ID of the session, signed. The API uses it to keep
        demonstrations apart, and refuses it as soon as the session has ended.

        Args:
            session: A session that was just loaded.

        Returns:
            Tokens that never outlive the session.
        """
        # At least one second, because a token without a lifetime makes no sense.
        lifetime = max(
            1,
            min(
                self._settings.demo_token_lifetime_seconds, session.remaining_seconds()
            ),
        )
        now = time.time()

        # Issues the token of one actor.
        def issue(actor_id: uuid.UUID, role: ActorRole) -> str:
            """Create a token for this session.

            Args:
                actor_id: Actor of the session.
                role: Role of the actor.
            """
            actor = Actor(id=actor_id, role=role, demo_session_id=session.id)
            return create_access_token(actor, self._settings.jwt_secret, lifetime, now)

        actors = {
            ActorRole.CUSTOMER: session.customer_ids,
            ActorRole.RESTAURANT: session.restaurant_ids,
            ActorRole.RIDER: session.rider_ids,
        }
        return DemoTokens(
            by_actor={
                actor_id: issue(actor_id, role)
                for role, actor_ids in actors.items()
                for actor_id in actor_ids
            },
            expires_in_seconds=lifetime,
        )

    # Lists whom the visitor can play.
    async def list_actors(self, session: DemoSession) -> DemoActors:
        """Return the actors of a session, and no others.

        Args:
            session: The visitor's session.

        Returns:
            Its customers, restaurants and riders, each sorted by name.
        """
        async with self._database.begin():
            return DemoActors(
                list(await self._actors.find_customers(session.customer_ids)),
                list(await self._actors.find_restaurants(session.restaurant_ids)),
                list(await self._actors.find_riders(session.rider_ids)),
            )

    # Lists where the visitor can order.
    async def list_restaurants(self, session: DemoSession) -> Sequence[Restaurant]:
        """Return the restaurants of a session, and no others.

        Args:
            session: The visitor's session.

        Returns:
            Its restaurants, sorted by name.
        """
        async with self._database.begin():
            return await self._actors.find_restaurants(session.restaurant_ids)

    # Lets only people in who know the code.
    async def _check_access(self, access_code: SecretStr, client: str) -> None:
        """Count the attempt, and then compare the code.

        Counting comes first, so that many guesses at the same moment cannot slip
        through. A right code is taken back afterwards: only wrong ones count.

        Args:
            access_code: Code the visitor entered.
            client: The visitor's network address.

        Raises:
            DemoRateLimitError: After too many wrong codes, even with the right one.
            InvalidAccessCodeError: If the code is wrong.
        """
        attempts, wait = await self._sessions.count_attempt(
            client, self._settings.demo_attempt_window_seconds
        )
        if attempts > self._settings.demo_max_attempts:
            logger.warning("Demo access blocked after too many attempts")
            raise DemoRateLimitError("Too many attempts. Please wait a while.", wait)
        # compare_digest takes equally long for every wrong code. "==" stops at the
        # first difference, which would reveal how much of a guess was right.
        if not hmac.compare_digest(
            access_code.get_secret_value().encode(),
            self._settings.demo_access_code.get_secret_value().encode(),
        ):
            logger.warning("Demo access refused: wrong code")
            raise InvalidAccessCodeError
        await self._sessions.forgive_attempt(client)

    # Takes one of the limited places.
    async def _reserve(self, secret: str) -> datetime:
        """Reserve a place for a new session.

        Args:
            secret: Its secret.

        Returns:
            When the session will end.

        Raises:
            DemoFullError: If too many sessions are running.
            DemoRateLimitError: If too many were started within an hour.
        """
        result, number = await self._sessions.reserve(
            secret,
            self._settings.demo_session_lifetime_seconds,
            self._settings.demo_max_active_sessions,
            self._settings.demo_max_new_sessions_per_hour,
        )
        if result is ReservationResult.FULL:
            raise DemoFullError
        if result is ReservationResult.TOO_MANY:
            raise DemoRateLimitError(
                "Too many demos were started within the last hour. "
                "Please try again later.",
                number,
            )
        return datetime.fromtimestamp(number / 1000, UTC)

    # Creates the actors of a session.
    async def _create_session(self, ends_at: datetime) -> DemoSession:
        """Save the record of the session, and the actors that belong to it.

        All of them are saved in one transaction, so there is never a session with only
        some of its actors.

        Args:
            ends_at: When the session will end.

        Returns:
            The new session.
        """
        record = DemoSessionRecord(id=uuid.uuid4(), expires_at=ends_at)
        actors = create_demo_actors(
            record.id,
            Location(
                lat=self._settings.demo_latitude, lng=self._settings.demo_longitude
            ),
        )
        async with self._database.begin():
            await self._scopes.add(record)
            await self._actors.add_actors(
                [*actors.customers, *actors.restaurants, *actors.riders]
            )
        return DemoSession(
            id=record.id,
            customer_ids=[customer.id for customer in actors.customers],
            restaurant_ids=[restaurant.id for restaurant in actors.restaurants],
            rider_ids=[rider.id for rider in actors.riders],
            expires_at=ends_at,
        )
