"""Tests of configuration validation."""

from ipaddress import ip_network

import pytest
from pydantic import ValidationError

from app.core.config import Settings, find_secret_problem

# A complete setup for a public server. Every value is made up.
PRODUCTION = {
    "app_env": "production",
    "database_url": "postgresql+asyncpg://tomato:made-up-Kq7xV2mWz9Lp@db/tomato",
    "redis_url": "redis://:made-up-Hn4tR8bYc3Js@redis:6379/0",
    "payment_webhook_secret": "made-up-Gd6wP1fXk5Mv",
    "jwt_secret": "made-up-Tz8qB3nLr7Ch-Ws2jF9yDk4Xe",
    "demo_mode_enabled": True,
    "demo_access_code": "made-up-Vb5sN0gQa8Ru",
    "operations_mode_enabled": True,
    "operations_access_code": "made-up-Jm1cE6hTo3Zi",
}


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
        pytest.param(
            {"app_env": "production", "eval_api_enabled": True}, id="eval-in-prod"
        ),
        pytest.param({"demo_mode_enabled": True}, id="demo-without-code"),
        pytest.param(
            {"demo_mode_enabled": True, "demo_access_code": "fake-secret"},
            id="short-demo-code",
        ),
        pytest.param(
            {
                "app_env": "production",
                "demo_mode_enabled": True,
                "demo_access_code": "fake-secret-long-enough",
                "demo_cookie_secure": False,
            },
            id="insecure-cookie-in-prod",
        ),
        pytest.param({"operations_mode_enabled": True}, id="operators-without-code"),
        pytest.param(
            {"operations_mode_enabled": True, "operations_access_code": "fake-secret"},
            id="short-operator-code",
        ),
        pytest.param(
            {
                "demo_mode_enabled": True,
                "demo_access_code": "fake-secret-long-enough",
                "operations_mode_enabled": True,
                "operations_access_code": "fake-secret-long-enough",
            },
            id="visitors-would-be-operators",
        ),
        pytest.param(
            {
                "app_env": "production",
                "operations_mode_enabled": True,
                "operations_access_code": "fake-secret-long-enough",
                "operations_cookie_secure": False,
            },
            id="insecure-operator-cookie-in-prod",
        ),
        pytest.param(
            {
                "worker_heartbeat_interval_seconds": 5,
                "worker_heartbeat_ttl_seconds": 9.9,
            },
            id="silent-between-two-heartbeats",
        ),
        pytest.param({"system_metrics_max_age_seconds": 0}, id="counting-nonstop"),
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
            {"restaurant_acceptance_timeout_seconds": 0}, id="no-time-for-restaurants"
        ),
        pytest.param({"refund_max_attempts": 0}, id="refunds-never-tried"),
        pytest.param({"refund_retry_base_seconds": 0}, id="refunding-nonstop"),
        pytest.param({"refund_retry_max_seconds": 1}, id="refund-retry-limit"),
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


# Checks the setup of a public demonstration.
def test_strong_secrets_are_accepted_in_production() -> None:
    """With random secrets and secure cookies, both modes may run in production."""
    settings = Settings(_env_file=None, **PRODUCTION)

    assert settings.demo_cookie_secure is True
    assert settings.operations_cookie_secure is True
    assert "made-up" not in repr(settings)


# Checks that no insecure value can reach a public server.
@pytest.mark.parametrize(
    ("change", "setting"),
    [
        ({"jwt_secret": "a" * 40}, "JWT_SECRET"),
        # The value from the project description, which everybody can read.
        ({"payment_webhook_secret": "whsec_aiopen_r2_test"}, "PAYMENT_WEBHOOK_SECRET"),
        ({"payment_webhook_secret": "x"}, "PAYMENT_WEBHOOK_SECRET"),
        ({"payment_webhook_tolerance_seconds": 0}, "PAYMENT_WEBHOOK_TOLERANCE_SECONDS"),
        ({"database_url": "postgresql+asyncpg://tomato@db/tomato"}, "DATABASE_URL"),
        (
            {"database_url": "postgresql+asyncpg://tomato:change-me@db/tomato"},
            "DATABASE_URL",
        ),
        ({"redis_url": "redis://redis:6379/0"}, "REDIS_URL"),
        ({"redis_url": "redis://:redis@redis:6379/0"}, "REDIS_URL"),
        ({"demo_access_code": "change-me-change-me"}, "DEMO_ACCESS_CODE"),
        ({"operations_access_code": "1212121212121212"}, "OPERATIONS_ACCESS_CODE"),
    ],
)
def test_production_refuses_insecure_values(
    change: dict[str, object], setting: str
) -> None:
    """The program does not start. The error names the setting, never its value."""
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, **(PRODUCTION | change))

    message = str(error.value)
    assert setting in message
    assert "made-up" not in message
    for value in change.values():
        assert str(value) not in message or value == 0


# Checks that nobody has to repair one problem after the other.
def test_production_names_all_problems_at_once() -> None:
    """A single attempt shows everything that is wrong."""
    with pytest.raises(ValidationError) as error:
        Settings(
            _env_file=None,
            **(PRODUCTION | {"redis_url": "redis://redis", "jwt_secret": "b" * 32}),
        )

    assert "JWT_SECRET is too simple" in str(error.value)
    assert "The password in REDIS_URL is missing" in str(error.value)


# Checks that development stays simple.
def test_simple_values_are_fine_during_development() -> None:
    """The same values are accepted on the own computer."""
    settings = Settings(
        _env_file=None,
        app_env="development",
        database_url="postgresql+asyncpg://tomato:change-me@localhost/tomato",
        redis_url="redis://localhost",
        payment_webhook_secret="whsec_aiopen_r2_test",
        jwt_secret="a" * 32,
    )

    assert settings.app_env == "development"


# Checks the judgement about single values.
@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("", "is missing"),
        ("Change-Me", "is a public example value"),
        ("please-change-me-now-0123456789", "is a public example value"),
        ("k7Qx9Zm2", "must have at least 16 characters"),
        ("abababababababababab", "is too simple, use a random value"),
        ("k7Qx9Zm2Wv5Rt8Lp", None),
    ],
)
def test_weak_secrets_are_recognised(value: str, problem: str | None) -> None:
    """Missing, public, short and repetitive values are found."""
    assert find_secret_problem(value) == problem


# Checks the list of proxies.
def test_trusted_proxies_are_read_from_text(
    monkeypatch: pytest.MonkeyPatch, unreachable_settings: Settings
) -> None:
    """Addresses and networks are separated by commas. By default, there are none."""
    monkeypatch.setenv("TRUSTED_PROXIES", " 10.0.0.5, 172.20.0.0/16 ,")

    settings = Settings(_env_file=None, **PRODUCTION)

    assert settings.trusted_proxies == (
        ip_network("10.0.0.5"),
        ip_network("172.20.0.0/16"),
    )
    assert unreachable_settings.trusted_proxies == ()


# Checks that the list cannot be used to switch the protection off.
@pytest.mark.parametrize("value", ["*", "0.0.0.0/0", "::/0", "10.0.0.0/8, 0.0.0.0/0"])
def test_nobody_can_trust_every_address(value: str) -> None:
    """Otherwise every visitor could invent an address."""
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **PRODUCTION, trusted_proxies=value)


# Checks that nobody switches the demo mode on by accident.
def test_demo_mode_is_disabled_by_default(unreachable_settings: Settings) -> None:
    """Without DEMO_MODE_ENABLED, there is no demo mode."""
    assert unreachable_settings.demo_mode_enabled is False
