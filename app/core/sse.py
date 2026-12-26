"""Server-Sent Events: a text format for one HTTP response that never ends.

An event is a few lines followed by an empty line. The empty line tells the
client that the event is complete:

    event: tracking_update
    data: {"status": "PICKED_UP"}

A line that starts with a colon is a comment. Clients ignore it.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable

from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

# Shows proxies and clients that a silent connection is still alive.
HEARTBEAT = ": heartbeat\n\n"


# Builds the text of one event.
def format_event(name: str, data: BaseModel) -> str:
    """Write an event in the format of Server-Sent Events.

    There is deliberately no ``id`` line. It would let clients ask for missed
    events with ``Last-Event-ID``, but we keep no old events to send again.

    Args:
        name: Type of the event.
        data: Content. Its JSON has no line breaks, so one data line is enough.

    Returns:
        The complete event with the empty line at its end.
    """
    return f"event: {name}\ndata: {data.model_dump_json()}\n\n"


# Sends events until they end or the client is gone.
class EventStreamResponse(StreamingResponse):
    """An HTTP response that stays open and always cleans up.

    Starlette ends the response when the client disconnects. This class adds two
    guarantees: the cleanup runs in every case, and a client that has stopped
    reading cannot hold on to its place forever.
    """

    media_type = "text/event-stream"

    # Stores the events and what to do at the end.
    def __init__(
        self,
        events: AsyncIterator[str],
        on_close: Callable[[], None],
        send_timeout_seconds: float,
    ) -> None:
        """Prepare the response.

        Args:
            events: Complete events and comments.
            on_close: Called exactly once at the end. It is an ordinary function,
                because a cancelled task may not be able to wait for anything.
            send_timeout_seconds: Longest time for handing over one event.
        """
        super().__init__(
            events,
            headers={
                # Tracking data is private and outdated a moment later.
                "Cache-Control": "no-store",
                # Nginx would otherwise collect events before passing them on.
                "X-Accel-Buffering": "no",
            },
        )
        self._on_close = on_close
        self._send_timeout = send_timeout_seconds

    # Runs the whole response.
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send all events, then clean up, whatever happened.

        The cleanup is not inside the generator that creates the events: if the
        client leaves before the first event, that code would never run.

        Args:
            scope: Details of the request.
            receive: Reports, among other things, that the client disconnected.
            send: Passes data to the server.
        """

        # Passes data on, but waits only for a limited time.
        async def send_in_time(message: Message) -> None:
            """Send one message.

            Normally this takes no time, because the server has a buffer. If the
            client does not read, the buffer fills up and sending has to wait.

            Args:
                message: Part of the response.
            """
            async with asyncio.timeout(self._send_timeout):
                await send(message)

        try:
            await super().__call__(scope, receive, send_in_time)
        except TimeoutError:
            logger.info("Client does not read, connection given up")
        finally:
            self._on_close()
