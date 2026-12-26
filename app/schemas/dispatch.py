"""Formats of the events that start the search for a rider."""

import uuid
from datetime import datetime

from pydantic import BaseModel

SCHEMA_VERSION = 1


# Describes what the order service stores in the outbox.
class ReadyEventPayload(BaseModel):
    """Payload of an ``ORDER_READY_FOR_DISPATCH`` event."""

    order_id: uuid.UUID
    restaurant_id: uuid.UUID


# Describes what the dispatch worker will receive.
class DispatchMessage(BaseModel):
    """One message in the Redis Stream.

    Redis stores each field as text. Validating the fields of a stream entry with
    this class turns them back into UUIDs and a time.

    Attributes:
        event_id: ID of the outbox event. It is the same in every copy of the
            message, so consumers can recognise a repetition. Redis gives each
            copy an entry ID of its own, which is useless for that.
        event_type: What happened.
        order_id: Order that needs a rider.
        restaurant_id: Restaurant where the food is waiting.
        created_at: When the event was created, not when it was sent.
        schema_version: Increased when the format changes incompatibly.
    """

    event_id: uuid.UUID
    event_type: str
    order_id: uuid.UUID
    restaurant_id: uuid.UUID
    created_at: datetime
    schema_version: int = SCHEMA_VERSION

    # Prepares the message for XADD.
    def to_fields(self) -> dict[str, str]:
        """Return every field as text, with the time in ISO 8601 format."""
        return {
            name: str(value) for name, value in self.model_dump(mode="json").items()
        }
