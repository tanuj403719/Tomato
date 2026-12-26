"""Creation and verification of HMAC-SHA256 webhook signatures."""

import hashlib
import hmac
import re

from pydantic import SecretStr

from app.exceptions.payments import InvalidSignatureError

# Exactly "t=<seconds>,v1=<64 hexadecimal characters>". A strict pattern means
# nothing unexpected reaches the code below. Twelve digits cover any realistic
# time in seconds while rejecting milliseconds.
_SIGNATURE_HEADER = re.compile(r"t=([0-9]{1,12}),v1=([0-9a-fA-F]{64})")


# Calculates the signature of a message.
def compute_signature(secret: SecretStr, timestamp: str, raw_body: bytes) -> str:
    """Compute HMAC-SHA256 over ``timestamp + "." + raw_body``.

    Args:
        secret: Secret shared with the sender.
        timestamp: Unix time in seconds, exactly as written in the header.
        raw_body: Request body, exactly as received.

    Returns:
        The signature as 64 lower-case hexadecimal characters.
    """
    message = timestamp.encode("ascii") + b"." + raw_body
    key = secret.get_secret_value().encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()


# Decides whether a request really comes from the payment sender.
def verify_signature(
    header: str | None,
    raw_body: bytes,
    secret: SecretStr,
    tolerance_seconds: int,
    current_time: float,
) -> None:
    """Verify the ``X-Signature`` header of a webhook request.

    Args:
        header: Header value, or None if it was not sent.
        raw_body: Request body, exactly as received.
        secret: Secret shared with the sender.
        tolerance_seconds: Largest accepted difference between the signed time
            and now, in either direction. Zero accepts any time.
        current_time: Current Unix time. Passed in so tests can control it.

    Raises:
        InvalidSignatureError: If the signature cannot be trusted, for
            whatever reason.
    """
    match = _SIGNATURE_HEADER.fullmatch(header or "")
    if match is None:
        raise InvalidSignatureError
    timestamp, received_signature = match.groups()

    expected_signature = compute_signature(secret, timestamp, raw_body)
    # compare_digest does not reveal, through its duration, how much of a
    # guessed signature was right.
    if not hmac.compare_digest(expected_signature, received_signature.lower()):
        raise InvalidSignatureError

    # A valid but old signature may be a recorded request being sent again.
    if tolerance_seconds and abs(current_time - int(timestamp)) > tolerance_seconds:
        raise InvalidSignatureError
