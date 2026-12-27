"""Application configuration loaded from environment variables."""

from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network
from typing import Annotated, Any, Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import (
    Field,
    IPvAnyNetwork,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Values that stand in public files, such as our own .env.example, or that everybody
# tries first. Compared in lower case.
_PUBLIC_SECRETS = frozenset(
    {
        "whsec_aiopen_r2_test",
        "change-me",
        "changeme",
        "password",
        "postgres",
        "redis",
        "secret",
        "tomato",
    }
)
# A random value of this length cannot be guessed.
_SECRET_MIN_LENGTH = 16
# Random text has many different characters. "aaaaaaaaaaaaaaaaaaaa" is long, but the
# first thing a guessing program tries.
_SECRET_MIN_VARIETY = 6


# Judges a secret without ever repeating it.
def find_secret_problem(value: str) -> str | None:
    """Say why a secret is too weak for a public server.

    Args:
        value: The secret. It never becomes part of the answer.

    Returns:
        The reason, or None if nothing is wrong.
    """
    if not value:
        return "is missing"
    if value.lower() in _PUBLIC_SECRETS or "change-me" in value.lower():
        return "is a public example value"
    if len(value) < _SECRET_MIN_LENGTH:
        return f"must have at least {_SECRET_MIN_LENGTH} characters"
    if len(set(value)) < _SECRET_MIN_VARIETY:
        return "is too simple, use a random value"
    return None


# Finds the password within an address.
def _read_password(url: SecretStr) -> str:
    """Return the password of a connection URL, or an empty text if it has none.

    Args:
        url: For example ``redis://:password@host:6379/0``.
    """
    # Characters such as "@" are written as "%40" in an address.
    return unquote(urlsplit(url.get_secret_value()).password or "")


# Holds every configurable value of the application in one validated object.
class Settings(BaseSettings):
    """Validated application settings.

    Each field is filled from the environment variable with the same name in
    upper case, for example ``db_pool_size`` from ``DB_POOL_SIZE``. Real
    environment variables take priority over values in the ``.env`` file.

    Raises:
        pydantic.ValidationError: If a required value is missing or invalid.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        # .env also holds values used only by Docker Compose; ignore those.
        extra="ignore",
        # Keep rejected values (possibly credentials) out of error messages.
        hide_input_in_errors=True,
    )

    # --- Application ---
    app_name: str = "Tomato Live API"
    app_env: Literal["development", "test", "production"] = "development"
    app_debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # --- Protection of the server ---
    # Largest body of a request. Orders and payment events need less than 2 KB.
    max_request_body_bytes: int = Field(default=65_536, ge=1024, le=10_485_760)
    # Proxies that may tell us the address of the visitor, separated by commas. Empty
    # means that nobody may. NoDecode: the value is plain text and no JSON.
    trusted_proxies: Annotated[tuple[IPvAnyNetwork, ...], NoDecode] = ()

    # --- Connection URLs: required, so they have no default ---
    database_url: SecretStr
    redis_url: SecretStr

    # --- PostgreSQL connection pool ---
    db_pool_size: int = Field(default=20, ge=1)
    # Connections above the size are closed after each use. In a rush, opening them
    # again and again costs more than the work they do.
    db_max_overflow: int = Field(default=0, ge=0)
    db_pool_timeout_seconds: float = Field(default=10, gt=0)
    db_pool_recycle_seconds: int = Field(default=1800, gt=0)
    db_connect_timeout_seconds: float = Field(default=5, gt=0)
    # Longest time for one command, including the wait for locks.
    db_command_timeout_seconds: float = Field(default=10, gt=0)

    # --- Redis connection pool ---
    # At least two: order tracking keeps one of them for its subscription.
    redis_max_connections: int = Field(default=50, ge=2)
    redis_timeout_seconds: float = Field(default=5, gt=0)
    # Start of every key name, so that several systems can share one Redis.
    redis_key_prefix: str = Field(default="tomato", pattern=r"^[a-z0-9-]+$")

    # --- Health checks ---
    health_check_timeout_seconds: float = Field(default=2, gt=0)

    # --- Rider locations ---
    # A rider without a location update for longer than this is offline.
    rider_inactivity_timeout_seconds: int = Field(default=60, gt=0)
    # Used when a search does not ask for a specific radius.
    rider_search_radius_km: float = Field(default=3, gt=0)
    # Most riders one search examines, including stale and full ones.
    rider_search_max_candidates: int = Field(default=1000, gt=0)

    # --- Outbox publisher ---
    # Pause after a pass that found few or no events.
    outbox_poll_interval_seconds: float = Field(default=0.2, ge=0.05)
    # Most events one publisher claims at a time.
    outbox_batch_size: int = Field(default=20, ge=1, le=1000)
    # Delay after the first failure; it doubles up to the maximum.
    outbox_retry_base_seconds: float = Field(default=1, gt=0)
    outbox_retry_max_seconds: float = Field(default=60, gt=0)
    # How long claimed events are reserved for one publisher.
    outbox_claim_lease_seconds: float = Field(default=30, gt=0)
    # Longest time for one transaction or one message.
    outbox_operation_timeout_seconds: float = Field(default=5, gt=0)
    # Added to the prefix: tomato:dispatch:stream.
    dispatch_stream_name: str = Field(
        default="dispatch:stream", pattern=r"^[a-z0-9-]+(:[a-z0-9-]+)*$"
    )
    # Finished messages above this number are deleted. Unfinished ones never are.
    dispatch_stream_max_length: int = Field(default=10_000, ge=100)

    # --- Dispatch worker: reading the stream ---
    dispatch_consumer_group: str = Field(
        default="dispatch-workers", pattern=r"^[a-z0-9-]+$"
    )
    # Most messages one worker takes at a time.
    dispatch_stream_read_count: int = Field(default=10, ge=1, le=1000)
    # How long Redis holds a read open while there are no messages. Zero would
    # mean forever, and the worker could not be stopped.
    dispatch_stream_block_ms: int = Field(default=2000, ge=1)
    # Messages unconfirmed for longer than this are taken over by any worker.
    dispatch_pending_idle_timeout_seconds: float = Field(default=30, gt=0)

    # --- Dispatch worker: offering orders to riders ---
    # 1 asks one rider after another; 3 asks three at once.
    dispatch_offer_batch_size: int = Field(default=1, ge=1, le=20)
    # How long a rider can accept.
    dispatch_offer_ttl_seconds: float = Field(default=30, ge=1)
    # Pause after a search that found nobody.
    dispatch_no_rider_retry_seconds: float = Field(default=5, gt=0)
    # Pause before the same rider is asked about the same order again.
    dispatch_rider_cooldown_seconds: float = Field(default=30, ge=0)

    # --- Dispatch worker: scheduling ---
    dispatch_scheduler_poll_interval_seconds: float = Field(default=0.5, ge=0.05)
    # Most jobs one worker claims at a time.
    dispatch_job_batch_size: int = Field(default=10, ge=1, le=1000)
    # How long claimed jobs are reserved for one worker.
    dispatch_claim_lease_seconds: float = Field(default=30, gt=0)
    # Longest time for one transaction, one search or one Redis command.
    dispatch_operation_timeout_seconds: float = Field(default=5, gt=0)
    # Delay after a technical failure; it doubles up to the maximum.
    dispatch_retry_base_seconds: float = Field(default=1, gt=0)
    dispatch_retry_max_seconds: float = Field(default=30, gt=0)

    # --- Dispatch worker: repairs and cleanup ---
    # Pause between two searches for orders whose message was lost.
    dispatch_reconcile_interval_seconds: float = Field(default=30, ge=1)
    # A published event without a job counts as lost after this time.
    dispatch_reconcile_grace_seconds: float = Field(default=60, gt=0)
    # Most orders one round repairs.
    dispatch_reconcile_batch_size: int = Field(default=50, ge=1, le=1000)
    # Pause between two removals of riders who are gone.
    rider_cleanup_interval_seconds: float = Field(default=60, ge=1)
    # Age at which the position of an offline rider is deleted.
    rider_cleanup_after_seconds: int = Field(default=600, gt=0)

    # --- Restaurants ---
    # How long a restaurant can accept a paid order. After that, the order is cancelled
    # and the customer gets the money back. Orders keep the deadline that they got with
    # their payment, so a change here applies only to later payments.
    restaurant_acceptance_timeout_seconds: float = Field(default=120, ge=1, le=86400)

    # --- Refunds ---
    # Attempts to give the money back before a person has to help.
    refund_max_attempts: int = Field(default=10, ge=1, le=100)
    # Delay after the first failure; it doubles up to the maximum. With these values,
    # the ten attempts are spread over about a quarter of an hour.
    refund_retry_base_seconds: float = Field(default=2, gt=0)
    refund_retry_max_seconds: float = Field(default=300, gt=0)

    # --- Accepting offers ---
    # Longest time for one acceptance, including waiting for locks and retries.
    # The upper limit keeps a stuck request from blocking others for long.
    offer_acceptance_timeout_seconds: float = Field(default=5, gt=0, le=30)

    # --- Order tracking ---
    # Longest silence in a stream. Many proxies cut connections after 60 seconds.
    tracking_heartbeat_seconds: float = Field(default=15, gt=0, lt=60)
    # How often every tracked order is read again, even without a notification.
    tracking_refresh_interval_seconds: float = Field(default=5, ge=0.5)
    # Longest time for reading states, and for sending to a client.
    tracking_operation_timeout_seconds: float = Field(default=5, gt=0)
    # Longest time by which a notification may delay a request.
    tracking_notify_timeout_seconds: float = Field(default=0.5, gt=0, le=5)
    # Most open streams per API process.
    tracking_max_streams: int = Field(default=2000, ge=1)

    # --- Payment webhook ---
    # Required and not empty: with an empty secret, anyone could sign events.
    payment_webhook_secret: SecretStr = Field(min_length=1)
    # Zero turns the age check off.
    payment_webhook_tolerance_seconds: int = Field(default=300, ge=0)

    # --- Authentication tokens ---
    # HMAC-SHA256 should have a key of at least 32 bytes (RFC 7518).
    jwt_secret: SecretStr = Field(min_length=32)
    jwt_lifetime_seconds: int = Field(default=86400, gt=0)

    # --- Evaluator API ---
    # Off unless switched on: it hands out tokens without any login.
    eval_api_enabled: bool = False

    # --- Demo mode ---
    # Off unless switched on. The website then offers a prepared demonstration.
    demo_mode_enabled: bool = False
    # Visitors must enter it. Required, and long enough, once the mode is on.
    demo_access_code: SecretStr = SecretStr("")
    # Every session ends after this time, however much it is used.
    demo_session_lifetime_seconds: int = Field(default=7200, ge=300, le=86400)
    # The browser gets new tokens through its session, so each one can be short.
    demo_token_lifetime_seconds: int = Field(default=900, ge=60, le=3600)
    # Limits on what visitors can create, even with the right code.
    demo_max_active_sessions: int = Field(default=5, ge=1, le=100)
    demo_max_new_sessions_per_hour: int = Field(default=20, ge=1, le=1000)
    # Wrong codes, counted for each network address.
    demo_max_attempts: int = Field(default=10, ge=1)
    demo_attempt_window_seconds: int = Field(default=600, ge=1)
    # What one session may do. One round of all twelve scenarios needs about 22.
    demo_max_orders: int = Field(default=100, ge=1, le=10_000)
    demo_max_streams: int = Field(default=12, ge=1)
    # Requests per second, on average. For a moment, five times as many are possible.
    demo_requests_per_second: float = Field(default=20, gt=0)
    demo_operations_per_second: float = Field(default=10, gt=0)
    # The same, but for each rider.
    demo_locations_per_second: float = Field(default=2, gt=0)
    demo_acceptances_per_second: float = Field(default=2, gt=0)
    # Records of a session may be deleted this long after its end. Only the command
    # app.commands.clean_demos does that, and only if somebody starts it.
    demo_retention_days: int = Field(default=7, ge=1)
    # Centre of the area. The restaurants are 1 km and the customers 1.8 km away from
    # it.
    demo_latitude: float = Field(default=28.61, ge=-90, le=90)
    demo_longitude: float = Field(default=77.03, ge=-180, le=180)
    # Sends the session cookie only over HTTPS.
    demo_cookie_secure: bool = True

    # --- Worker heartbeats ---
    # How often each background worker reports to Redis that it is alive.
    worker_heartbeat_interval_seconds: float = Field(default=5, ge=0.1)
    # How long one report counts. After that, the worker is called silent.
    worker_heartbeat_ttl_seconds: float = Field(default=20, gt=0)
    # In a container, each worker also renews the date of this file, and Docker looks at
    # it. Empty means that there is no such file.
    worker_alive_file: str = ""

    # --- Operations mode ---
    # Off unless switched on. It shows operators the queues and workers of the whole
    # system. The control center of a demonstration works without it.
    operations_mode_enabled: bool = False
    # Operators must enter it. Required, long enough, and not the code of the demo mode.
    operations_access_code: SecretStr = SecretStr("")
    # After this time, an operator has to enter the code again.
    operations_session_lifetime_seconds: int = Field(default=1800, ge=60, le=14400)
    # Wrong codes of operators, counted for each network address.
    operations_max_attempts: int = Field(default=5, ge=1)
    operations_attempt_window_seconds: int = Field(default=600, ge=1)
    # Sends the operator's cookie only over HTTPS.
    operations_cookie_secure: bool = True
    # For how long numbers about the whole system are reused for all callers together.
    # However many people watch, PostgreSQL and Redis are not asked more often.
    system_metrics_max_age_seconds: float = Field(default=5, ge=1)

    # Reads the list of proxies.
    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def split_trusted_proxies(cls, value: Any) -> Any:
        """Turn "10.0.0.5, 172.20.0.0/16" into a list.

        Args:
            value: Text from the environment, or a list from a test.

        Returns:
            The parts. Pydantic then checks that each one is an address or a network.
        """
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    # Rejects "trust everybody".
    @field_validator("trusted_proxies")
    @classmethod
    def forbid_trusting_everybody(
        cls, value: tuple[IPv4Network | IPv6Network, ...]
    ) -> tuple[IPv4Network | IPv6Network, ...]:
        """Check that no network contains the whole internet.

        Args:
            value: The networks.

        Returns:
            The unchanged networks.

        Raises:
            ValueError: If one of them contains every address. Then all visitors could
                invent the address under which they are counted.
        """
        if any(network.prefixlen == 0 for network in value):
            raise ValueError("must not contain every address")
        return value

    # Rejects database URLs that would not use the asynchronous driver.
    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        """Check that the database URL uses PostgreSQL through asyncpg.

        Args:
            value: The database URL, wrapped so that it cannot be printed.

        Returns:
            The unchanged URL.

        Raises:
            ValueError: If the URL does not start with the expected scheme.
        """
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("must start with postgresql+asyncpg://")
        return value

    # Rejects Redis URLs with an unsupported scheme.
    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr) -> SecretStr:
        """Check that the Redis URL uses a Redis scheme.

        Args:
            value: The Redis URL, wrapped so that it cannot be printed.

        Returns:
            The unchanged URL.

        Raises:
            ValueError: If the URL does not start with an expected scheme.
        """
        # rediss:// (double s) is Redis over an encrypted TLS connection.
        if not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("must start with redis:// or rediss://")
        return value

    # Prevents debug mode from being enabled in production by mistake.
    @model_validator(mode="after")
    def forbid_debug_in_production(self) -> Self:
        """Check that debug mode is off in production.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If debug mode is enabled in production.
        """
        # Debug mode returns tracebacks to API clients, exposing internals.
        if self.app_env == "production" and self.app_debug:
            raise ValueError("APP_DEBUG must be false in production")
        return self

    # Keeps strangers from creating actors on a public server.
    @model_validator(mode="after")
    def forbid_eval_api_in_production(self) -> Self:
        """Check that the evaluator API is off in production.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If the evaluator API is enabled in production.
        """
        if self.app_env == "production" and self.eval_api_enabled:
            raise ValueError("EVAL_API_ENABLED must be false in production")
        return self

    # Keeps example values and weak passwords off a public server.
    @model_validator(mode="after")
    def check_production_secrets(self) -> Self:
        """Check every secret, and the age check of payments, in production.

        During development, simple passwords are fine: the servers are only reachable
        from the same computer. On a public server, the same values would be an open
        door, and nobody would notice until it is too late. So the program does not
        start.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If something is missing, public or too simple. The message names
                the setting, never its value.
        """
        if self.app_env != "production":
            return self
        secrets = {
            "JWT_SECRET": self.jwt_secret.get_secret_value(),
            "PAYMENT_WEBHOOK_SECRET": self.payment_webhook_secret.get_secret_value(),
            "The password in DATABASE_URL": _read_password(self.database_url),
            "The password in REDIS_URL": _read_password(self.redis_url),
        }
        if self.demo_mode_enabled:
            secrets["DEMO_ACCESS_CODE"] = self.demo_access_code.get_secret_value()
        if self.operations_mode_enabled:
            secrets["OPERATIONS_ACCESS_CODE"] = (
                self.operations_access_code.get_secret_value()
            )
        problems = [
            f"{name} {problem}"
            for name, value in secrets.items()
            if (problem := find_secret_problem(value))
        ]
        # A recorded payment message could be sent again months later.
        if self.payment_webhook_tolerance_seconds == 0:
            problems.append("PAYMENT_WEBHOOK_TOLERANCE_SECONDS must not be 0")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    # Keeps the demo mode from being switched on without protection.
    @model_validator(mode="after")
    def check_demo_mode(self) -> Self:
        """Check the access code and the cookie of the demo mode.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If the demo mode is on but not protected well enough.
        """
        if not self.demo_mode_enabled:
            return self
        # Together with the limit on attempts, guessing is hopeless then.
        if len(self.demo_access_code.get_secret_value()) < 16:
            raise ValueError("DEMO_ACCESS_CODE must have at least 16 characters")
        if self.app_env == "production" and not self.demo_cookie_secure:
            raise ValueError("DEMO_COOKIE_SECURE must be true in production")
        return self

    # Keeps the operations mode from being switched on without protection.
    @model_validator(mode="after")
    def check_operations_mode(self) -> Self:
        """Check the access code and the cookie of the operations mode.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If the mode is on but not protected well enough.
        """
        if not self.operations_mode_enabled:
            return self
        code = self.operations_access_code.get_secret_value()
        if len(code) < 16:
            raise ValueError("OPERATIONS_ACCESS_CODE must have at least 16 characters")
        # Every visitor of the demonstration knows that code. With the same one, all of
        # them would be operators.
        if code == self.demo_access_code.get_secret_value():
            raise ValueError("OPERATIONS_ACCESS_CODE must differ from DEMO_ACCESS_CODE")
        if self.app_env == "production" and not self.operations_cookie_secure:
            raise ValueError("OPERATIONS_COOKIE_SECURE must be true in production")
        return self

    # Keeps healthy workers from looking dead.
    @model_validator(mode="after")
    def check_heartbeat_limits(self) -> Self:
        """Check that a worker may miss one report without being called silent.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If a report ends before the next but one is due.
        """
        if (
            self.worker_heartbeat_ttl_seconds
            < 2 * self.worker_heartbeat_interval_seconds
        ):
            raise ValueError(
                "WORKER_HEARTBEAT_TTL_SECONDS must be at least 2 times "
                "WORKER_HEARTBEAT_INTERVAL_SECONDS"
            )
        return self

    # Keeps the limits of the outbox publisher consistent.
    @model_validator(mode="after")
    def check_outbox_limits(self) -> Self:
        """Check that a claim lasts long enough and that delays can grow.

        Claiming, sending and recording may each take the full time limit. With a
        shorter claim, an event could be taken over while it is being sent.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If two values contradict each other.
        """
        shortest_lease = 3 * self.outbox_operation_timeout_seconds
        if self.outbox_claim_lease_seconds < shortest_lease:
            raise ValueError(
                "OUTBOX_CLAIM_LEASE_SECONDS must be at least 3 times "
                "OUTBOX_OPERATION_TIMEOUT_SECONDS"
            )
        if self.outbox_retry_max_seconds < self.outbox_retry_base_seconds:
            raise ValueError(
                "OUTBOX_RETRY_MAX_SECONDS must not be less than "
                "OUTBOX_RETRY_BASE_SECONDS"
            )
        return self

    # Keeps the limits of the dispatch worker consistent.
    @model_validator(mode="after")
    def check_dispatch_limits(self) -> Self:
        """Check that work fits into the time for which it is reserved.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If two values contradict each other.
        """
        step = self.dispatch_operation_timeout_seconds
        # Claiming, expiring old offers, searching, and saving new offers.
        if self.dispatch_claim_lease_seconds < 4 * step:
            raise ValueError(
                "DISPATCH_CLAIM_LEASE_SECONDS must be at least 4 times "
                "DISPATCH_OPERATION_TIMEOUT_SECONDS"
            )
        # Receiving, saving the job, and confirming the message.
        if self.dispatch_pending_idle_timeout_seconds < 3 * step:
            raise ValueError(
                "DISPATCH_PENDING_IDLE_TIMEOUT_SECONDS must be at least 3 times "
                "DISPATCH_OPERATION_TIMEOUT_SECONDS"
            )
        # Otherwise the client would give up while Redis is still waiting.
        if self.dispatch_stream_block_ms >= self.redis_timeout_seconds * 1000:
            raise ValueError(
                "DISPATCH_STREAM_BLOCK_MS must be shorter than REDIS_TIMEOUT_SECONDS"
            )
        if self.dispatch_retry_max_seconds < self.dispatch_retry_base_seconds:
            raise ValueError(
                "DISPATCH_RETRY_MAX_SECONDS must not be less than "
                "DISPATCH_RETRY_BASE_SECONDS"
            )
        # Until then, another worker may still take the message over.
        if (
            self.dispatch_reconcile_grace_seconds
            <= self.dispatch_pending_idle_timeout_seconds
        ):
            raise ValueError(
                "DISPATCH_RECONCILE_GRACE_SECONDS must be longer than "
                "DISPATCH_PENDING_IDLE_TIMEOUT_SECONDS"
            )
        # Riders who are still online must never be deleted.
        if self.rider_cleanup_after_seconds < self.rider_inactivity_timeout_seconds:
            raise ValueError(
                "RIDER_CLEANUP_AFTER_SECONDS must not be less than "
                "RIDER_INACTIVITY_TIMEOUT_SECONDS"
            )
        return self

    # Keeps the delays between refund attempts consistent.
    @model_validator(mode="after")
    def check_refund_limits(self) -> Self:
        """Check that the delays between two attempts can grow.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If the longest delay is shorter than the first one.
        """
        if self.refund_retry_max_seconds < self.refund_retry_base_seconds:
            raise ValueError(
                "REFUND_RETRY_MAX_SECONDS must not be less than "
                "REFUND_RETRY_BASE_SECONDS"
            )
        return self

    # Keeps a leak of one signing secret from affecting the other.
    @model_validator(mode="after")
    def require_separate_secrets(self) -> Self:
        """Check that tokens and webhooks are signed with different secrets.

        The payment sender knows the webhook secret. If tokens used the same
        one, that sender could create a token for any customer.

        Returns:
            The validated settings object.

        Raises:
            ValueError: If both secrets are equal.
        """
        if self.jwt_secret == self.payment_webhook_secret:
            raise ValueError("JWT_SECRET must differ from PAYMENT_WEBHOOK_SECRET")
        return self


# Provides the shared settings object, reading the environment only once.
@lru_cache
def get_settings() -> Settings:
    """Load the application settings.

    Returns:
        The same ``Settings`` instance on every call.

    Raises:
        pydantic.ValidationError: If a required value is missing or invalid.
    """
    return Settings()
