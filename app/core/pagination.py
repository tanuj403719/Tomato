"""Bookmarks for reading long lists page by page."""

import base64
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Self

from app.exceptions.orders import InvalidCursorError


# Joins the parts of a bookmark.
def encode_bookmark(*parts: object) -> str:
    """Write a place in a list as letters, digits, ``-`` and ``_``.

    The text is encoded, not secret.

    Args:
        *parts: Values whose text form does not contain ``|``.
    """
    text = "|".join(str(part) for part in parts)
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


# Separates the parts of a bookmark.
def decode_bookmark(text: str) -> list[str]:
    """Read a text written by ``encode_bookmark``.

    Args:
        text: Value received from the caller, which can be anything.

    Returns:
        The parts, whose number and content are not checked yet.

    Raises:
        ValueError: If the text is not even readable.
    """
    # The padding was cut off by encode_bookmark. Too much of it does no harm.
    raw = base64.b64decode(text + "==", altchars=b"-_", validate=False)
    # Both possible errors, of base64 and of UTF-8, are ValueErrors.
    return raw.decode().split("|")


# Reads the date of a bookmark.
def decode_moment(text: str) -> datetime:
    """Read a date that was written with ``isoformat``.

    Args:
        text: Part of a bookmark.

    Raises:
        ValueError: If it is no date.
        OverflowError: For the year 1 or 9999, which PostgreSQL's driver could not send
            either.
    """
    return datetime.fromisoformat(text).astimezone(UTC)


# Marks a place in a list that is sorted by date, newest first.
@dataclass(frozen=True)
class Cursor:
    """The last row of a page; the next page starts behind it.

    The ID is needed as well as the date: two orders can be created at the same
    moment, and then the date alone would not say which one came last.

    The text form is encoded, not secret. A changed cursor only leads to another
    place in the caller's own list, because the list is always filtered by owner.

    Attributes:
        created_at: Creation time of the last row.
        id: ID of the last row.
    """

    created_at: datetime
    id: uuid.UUID

    # Writes the cursor as text for a URL.
    def encode(self) -> str:
        """Return the cursor as letters, digits, ``-`` and ``_``."""
        return encode_bookmark(self.created_at.isoformat(), self.id)

    # Reads a cursor that a caller sent back.
    @classmethod
    def decode(cls, text: str) -> Self:
        """Read the text form.

        Args:
            text: Value received from the caller, which can be anything.

        Returns:
            The cursor.

        Raises:
            InvalidCursorError: If the text was not produced by ``encode``.
        """
        try:
            created_at, row_id = decode_bookmark(text)
            return cls(decode_moment(created_at), uuid.UUID(row_id))
        # A wrong number of parts is a ValueError, and so are bad dates and IDs.
        except (ValueError, OverflowError):
            raise InvalidCursorError from None
