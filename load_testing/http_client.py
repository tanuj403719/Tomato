"""A small HTTP/1.1 client that costs almost no time.

HTTPX needs about 0.9 ms of CPU per request on the development computer, so one
process can send about 600 per second. That is less than the larger profiles need.
The load generator would measure itself instead of the backend. This client needs
about 0.01 ms, because it does only what the harness needs. It uses the parser of
Uvicorn, ``httptools``, which is installed already.

Connections are kept open and used again, as real clients do.
"""

import asyncio
import json
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httptools

# Uvicorn closes a connection after 5 idle seconds. Leaving it a little earlier avoids
# sending a request into a connection that is being closed.
_MAX_IDLE_SECONDS = 4


# Holds one complete answer.
@dataclass(frozen=True, slots=True)
class Response:
    """Status and body of an answer.

    Attributes:
        status: HTTP status code.
        body: Bytes as received.
    """

    status: int
    body: bytes

    # Decodes the body.
    def json(self) -> Any:
        """Return the body as Python values."""
        return json.loads(self.body)


# Speaks HTTP over one connection.
class Connection(asyncio.Protocol):
    """One TCP connection that handles one request at a time.

    Attributes:
        is_open: Whether another request can be sent.
        idle_since: When the last answer was complete.
    """

    # Prepares a connection that is not open yet.
    def __init__(self) -> None:
        """Create the protocol object. asyncio connects it."""
        self.is_open = False
        self.idle_since = 0.0
        self._transport: asyncio.Transport | None = None
        self._parser: httptools.HttpResponseParser | None = None
        self._answer: asyncio.Future[Response] | None = None
        self._status: asyncio.Future[int] | None = None
        self._on_chunk: Callable[[bytes], None] | None = None
        self._chunks: list[bytes] = []

    # Sends a request.
    def send(
        self, request: bytes, on_chunk: Callable[[bytes], None] | None = None
    ) -> asyncio.Future[Response]:
        """Write a request and return its future answer.

        Args:
            request: Complete request.
            on_chunk: For streams: receives each part of a successful body at once.
                The body of the answer is empty then.
        """
        loop = asyncio.get_running_loop()
        self._parser = httptools.HttpResponseParser(self)
        self._chunks = []
        self._on_chunk = on_chunk
        self._status = loop.create_future() if on_chunk else None
        self._answer = loop.create_future()
        assert self._transport is not None
        self._transport.write(request)
        return self._answer

    # Waits for the start of a stream.
    async def wait_for_status(self) -> int:
        """Return the status code as soon as the headers have arrived."""
        assert self._status is not None
        return await self._status

    # Ends the connection.
    def close(self) -> None:
        """Close at once, without waiting for an answer."""
        self.is_open = False
        if self._transport is not None:
            self._transport.abort()

    # --- Called by asyncio ---

    # Stores the transport of a new connection.
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Remember where to write.

        Args:
            transport: The connection.
        """
        self._transport = transport  # type: ignore[assignment]
        self.is_open = True

    # Passes received bytes to the parser.
    def data_received(self, data: bytes) -> None:
        """Parse what arrived.

        Args:
            data: Received bytes.
        """
        assert self._parser is not None
        try:
            self._parser.feed_data(data)
        except httptools.HttpParserError:
            self.close()

    # Reports the end of the connection to whoever waits.
    def connection_lost(self, error: Exception | None) -> None:
        """Fail the current request, if there is one.

        Args:
            error: Reason, or None if the server closed normally.
        """
        self.is_open = False
        for future in (self._status, self._answer):
            if future is not None and not future.done():
                future.set_exception(ConnectionError("Connection closed"))
                # A stream that ended is no surprise if nobody waits any more.
                future.exception()

    # --- Called by the parser ---

    # Notes the status code.
    def on_headers_complete(self) -> None:
        """Announce the status. Only successful bodies are streamed."""
        assert self._parser is not None
        status = self._parser.get_status_code()
        if status != 200:
            self._on_chunk = None
        if self._status is not None and not self._status.done():
            self._status.set_result(status)

    # Collects or forwards a part of the body.
    def on_body(self, body: bytes) -> None:
        """Handle a part of the body.

        Args:
            body: Bytes without the framing of HTTP.
        """
        if self._on_chunk is not None:
            self._on_chunk(body)
        else:
            self._chunks.append(body)

    # Completes the answer.
    def on_message_complete(self) -> None:
        """Hand over the answer and decide whether the connection stays usable."""
        assert self._parser is not None and self._answer is not None
        self.idle_since = time.monotonic()
        if not self._parser.should_keep_alive():
            self.is_open = False
        if not self._answer.done():
            status = self._parser.get_status_code()
            self._answer.set_result(Response(status, b"".join(self._chunks)))


# Shares connections between requests.
class ConnectionPool:
    """Opens connections when needed and uses them again.

    The number of connections is limited by the number of requests at a time, which
    the caller controls.
    """

    # Stores the destination.
    def __init__(self, host: str, port: int) -> None:
        """Create an empty pool.

        Args:
            host: Address of the server.
            port: Port of the server.
        """
        self.host = host
        self.port = port
        self._idle: deque[Connection] = deque()

    # Provides a connection.
    async def acquire(self) -> Connection:
        """Return an open connection that nobody else uses."""
        while self._idle:
            # The one used last is the least likely to be closed soon.
            connection = self._idle.pop()
            if (
                connection.is_open
                and time.monotonic() - connection.idle_since < _MAX_IDLE_SECONDS
            ):
                return connection
            connection.close()
        return await self.open()

    # Opens another connection.
    async def open(self) -> Connection:
        """Return a new connection that is not part of the pool."""
        loop = asyncio.get_running_loop()
        _, connection = await loop.create_connection(Connection, self.host, self.port)
        return connection

    # Sends a request with a time limit.
    async def request(self, request: bytes, timeout_seconds: float) -> Response:
        """Send a complete request and return the answer.

        Args:
            request: Bytes from ``build_request``.
            timeout_seconds: Longest time, including a new connection.

        Raises:
            TimeoutError: If the time is over.
            OSError: If the connection failed.
        """
        connection = None
        try:
            async with asyncio.timeout(timeout_seconds):
                connection = await self.acquire()
                response = await connection.send(request)
        except BaseException:
            # A late answer would otherwise be taken for the next one.
            if connection is not None:
                connection.close()
            raise
        if connection.is_open:
            self._idle.append(connection)
        return response

    # Closes all connections that are not in use.
    def close(self) -> None:
        """Close the idle connections."""
        while self._idle:
            self._idle.pop().close()


# Writes a request as bytes.
def build_request(
    method: str, path: str, headers: bytes = b"", body: bytes = b""
) -> bytes:
    """Return a complete HTTP/1.1 request.

    Args:
        method: HTTP method.
        path: Path with query.
        headers: Complete header lines, each ending with a line break.
        body: JSON body, or empty.
    """
    head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n".encode() + headers
    if body or method == "POST":
        head += b"Content-Type: application/json\r\nContent-Length: %d\r\n" % len(body)
    return head + b"\r\n" + body


# Splits a stream into events.
class EventParser:
    """Turns the text of a Server-Sent Events stream into events."""

    # Stores who wants the events.
    def __init__(self, on_event: Callable[[str, Any], None]) -> None:
        """Create a parser.

        Args:
            on_event: Called with the name and the decoded data of each event.
                Heartbeats have the name ``heartbeat`` and no data.
        """
        self._on_event = on_event
        self._rest = b""

    # Handles the next piece of the stream.
    def feed(self, chunk: bytes) -> None:
        """Report every event that is complete now.

        Args:
            chunk: Received bytes. An event can be split over several chunks.
        """
        *blocks, self._rest = (self._rest + chunk).split(b"\n\n")
        for block in blocks:
            name, data = "", b""
            for line in block.split(b"\n"):
                if line.startswith(b"event: "):
                    name = line[7:].decode()
                elif line.startswith(b"data: "):
                    data = line[6:]
            if name:
                self._on_event(name, json.loads(data))
            else:
                self._on_event("heartbeat", None)
