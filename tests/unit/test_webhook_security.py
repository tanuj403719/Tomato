"""Tests of webhook signature verification."""

import pytest
from pydantic import SecretStr

from app.core.webhook_security import compute_signature, verify_signature
from app.exceptions.payments import InvalidSignatureError
from tests.helpers import sign_webhook

NOW = 1_700_000_000
BODY = b'{"id": "event-1"}'
SECRET = SecretStr("unit-test-secret")


# Runs the verification with values that are valid unless replaced.
def verify(
    header: str | None,
    body: bytes = BODY,
    tolerance_seconds: int = 300,
) -> None:
    """Verify a header at the fixed time ``NOW``.

    Args:
        header: Header value to verify.
        body: Body to verify it against.
        tolerance_seconds: Accepted age of the signature.

    Raises:
        InvalidSignatureError: If verification fails.
    """
    verify_signature(header, body, SECRET, tolerance_seconds, current_time=NOW)


# Checks our algorithm against an independent tool.
def test_signature_matches_openssl() -> None:
    """The result equals one calculated with ``openssl dgst -sha256 -hmac``."""
    body = (
        b'{"id":"payment_event_123","type":"payment.succeeded","data":'
        b'{"order_id":"3fa85f64-5717-4562-b3fc-2c963f66afa6","amount":500}}'
    )

    signature = compute_signature(SecretStr("whsec_aiopen_r2_test"), str(NOW), body)

    assert signature == (
        "226cc13f1f7d9589f90e059ba2a3bba4eda907e58226dffdd172809ca207652f"
    )


# Checks headers that must be accepted.
def test_valid_signature_is_accepted() -> None:
    """A correct signature passes, in lower or upper case hexadecimal."""
    header = sign_webhook(BODY, "unit-test-secret", NOW)
    timestamp, signature = header.split("v1=")

    verify(header)
    verify(f"{timestamp}v1={signature.upper()}")


# Checks signatures made for something else.
def test_changed_content_is_rejected() -> None:
    """A different body, time or secret makes the signature invalid."""
    header = sign_webhook(BODY, "unit-test-secret", NOW)

    with pytest.raises(InvalidSignatureError):
        # Same JSON meaning, one space fewer: the bytes are what counts.
        verify(header, body=b'{"id":"event-1"}')
    with pytest.raises(InvalidSignatureError):
        verify(header.replace(f"t={NOW}", f"t={NOW + 1}"))
    with pytest.raises(InvalidSignatureError):
        verify(sign_webhook(BODY, "another-secret", NOW))


# Checks headers that do not follow the agreed format.
@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "nonsense",
        f"t={NOW}",
        "v1=" + "a" * 64,
        f"t={NOW},v1=" + "a" * 63,
        f"t={NOW},v1=" + "g" * 64,
        "t=,v1=" + "a" * 64,
        "t=tomorrow,v1=" + "a" * 64,
        "t=-5,v1=" + "a" * 64,
        "t=1.5,v1=" + "a" * 64,
        # Unicode digits, which int() would accept.
        "t=\u0661\u0662,v1=" + "a" * 64,
        # Milliseconds instead of seconds.
        f"t={NOW}000,v1=" + "a" * 64,
        f"t={NOW},v1=" + "a" * 64 + "\n",
    ],
)
def test_malformed_header_is_rejected(header: str | None) -> None:
    """Anything but the exact format is refused without crashing."""
    with pytest.raises(InvalidSignatureError):
        verify(header)


# Checks the limits of the accepted time window.
@pytest.mark.parametrize(
    ("age_seconds", "is_accepted"),
    [(300, True), (301, False), (-300, True), (-301, False)],
)
def test_timestamp_freshness(age_seconds: int, is_accepted: bool) -> None:
    """Signatures from too long ago or too far ahead are refused."""
    header = sign_webhook(BODY, "unit-test-secret", NOW - age_seconds)

    if is_accepted:
        verify(header)
    else:
        with pytest.raises(InvalidSignatureError):
            verify(header)


# Checks that the time window can be turned off.
def test_zero_tolerance_accepts_any_time() -> None:
    """With tolerance 0, an old but correct signature passes."""
    verify(sign_webhook(BODY, "unit-test-secret", 1), tolerance_seconds=0)
