"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
