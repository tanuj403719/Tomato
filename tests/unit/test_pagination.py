"""Tests of the bookmarks for reading lists page by page."""

import base64
import uuid
from datetime import UTC, datetime

import pytest

from app.core.pagination import Cursor
from app.exceptions.orders import InvalidCursorError


# Encodes text the way a cursor is encoded.
def encode(text: str) -> str:
    """Return text in the outer form of a cursor.

    Args:
        text: Content, which may be nonsense.
    """
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


# Checks that nothing is lost on the way through the browser.
def test_cursor_survives_encoding() -> None:
    """Decoding returns exactly the same place, including microseconds."""
    cursor = Cursor(datetime(2026, 1, 2, 3, 4, 5, 678901, UTC), uuid.uuid4())

    text = cursor.encode()

    assert Cursor.decode(text) == cursor
    # Such text needs no further encoding in a URL.
    assert text.replace("-", "").replace("_", "").isalnum()


# Checks that arbitrary input never becomes a server error.
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param("not a cursor", id="nonsense"),
        pytest.param("ä€", id="not-ascii"),
        pytest.param("_____w", id="not-text"),
        pytest.param(encode("2026-01-01T00:00:00+00:00"), id="no-id"),
        pytest.param(encode(f"yesterday|{uuid.uuid4()}"), id="bad-date"),
        pytest.param(encode("2026-01-01T00:00:00+00:00|7"), id="bad-id"),
        pytest.param(
            encode(f"0001-01-01T00:00:00+23:00|{uuid.uuid4()}"), id="before-year-one"
        ),
    ],
)
def test_invalid_cursor_is_refused(text: str) -> None:
    """Anything that we did not create is refused with our own error."""
    with pytest.raises(InvalidCursorError):
        Cursor.decode(text)
