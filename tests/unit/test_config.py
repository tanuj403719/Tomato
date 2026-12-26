"""Tests of configuration validation."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


# Checks that credentials are masked when settings are printed.
def test_settings_do_not_reveal_credentials(unreachable_settings: Settings) -> None:
    """Printing the settings does not show passwords."""
    assert "fake-secret" not in repr(unreachable_settings)


# Checks that unusable configuration is rejected safely.
@pytest.mark.parametrize(
    "invalid_values",
    [
        pytest.param({"database_url": "mysql://u:fake-secret@h/d"}, id="database-url"),
        pytest.param({"redis_url": "http://:fake-secret@h"}, id="redis-url"),
        pytest.param({"app_env": "production", "app_debug": True}, id="debug-in-prod"),
        pytest.param({"db_pool_size": 0}, id="empty-pool"),
        pytest.param({"payment_webhook_secret": ""}, id="empty-webhook-secret"),
        pytest.param({"jwt_secret": "fake-secret"}, id="short-jwt-secret"),
        pytest.param(
            {"payment_webhook_secret": "fake-secret-for-tokens-0123456789"},
            id="same-secret-twice",
        ),
        pytest.param({"outbox_batch_size": 0}, id="empty-batch"),
        pytest.param({"outbox_poll_interval_seconds": 0}, id="polling-nonstop"),
        pytest.param({"outbox_claim_lease_seconds": 14.9}, id="lease-too-short"),
        pytest.param({"outbox_retry_max_seconds": 0.5}, id="retry-limit-below-base"),
        pytest.param({"dispatch_stream_name": "a b"}, id="stream-name"),
        pytest.param({"dispatch_consumer_group": ""}, id="group-name"),
        pytest.param({"dispatch_stream_block_ms": 0}, id="blocking-forever"),
        pytest.param({"dispatch_stream_block_ms": 5000}, id="blocking-too-long"),
        pytest.param(
            {"dispatch_pending_idle_timeout_seconds": 14.9}, id="reclaiming-too-early"
        ),
        pytest.param(
            {"dispatch_reconcile_grace_seconds": 30}, id="repairing-too-early"
        ),
        pytest.param({"rider_cleanup_after_seconds": 59}, id="deleting-online-riders"),
        pytest.param({"dispatch_offer_batch_size": 0}, id="no-offers"),
        pytest.param({"dispatch_offer_ttl_seconds": 0}, id="offers-without-time"),
        pytest.param(
            {"dispatch_scheduler_poll_interval_seconds": 0}, id="scheduling-nonstop"
        ),
        pytest.param({"dispatch_claim_lease_seconds": 19.9}, id="claim-too-short"),
        pytest.param({"dispatch_retry_max_seconds": 0.5}, id="dispatch-retry-limit"),
        pytest.param({"offer_acceptance_timeout_seconds": 0}, id="no-time-to-accept"),
        pytest.param(
            {"offer_acceptance_timeout_seconds": 31}, id="accepting-for-too-long"
        ),
    ],
)
def test_invalid_settings_are_rejected(invalid_values: dict[str, object]) -> None:
    """Invalid values raise an error that does not contain credentials."""
    valid_values = {
        "database_url": "postgresql+asyncpg://u:fake-secret@h/d",
        "redis_url": "redis://:fake-secret@h",
        "payment_webhook_secret": "fake-secret",
        "jwt_secret": "fake-secret-for-tokens-0123456789",
    }

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **(valid_values | invalid_values))

    assert "fake-secret" not in str(error.value)
