"""A network connection that tests can break and repair."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


# Stands between the application and a real server.
class TcpProxy:
    """Passes data on, until told to imitate an outage.

    The real server keeps running, so development is not disturbed.

    Attributes:
        port: Local port that clients connect to.
        connections: Number of clients that are connected now.
    """

    # Stores the destination.
    def __init__(self, host: str, port: int) -> None:
        """Create a proxy that does not listen yet.

        Args:
            host: Address of the real server.
            port: Port of the real server.
        """
        self._target = (host, port)
        self._server: asyncio.Server | None = None
        self._clients: set[asyncio.Task[None]] = set()
        self._flowing = asyncio.Event()
        self._flowing.set()
        self.port = 0

    # Counts open connections.
    @property
    def connections(self) -> int:
        """Return the number of connected clients."""
        return len(self._clients)

    # Starts or repeats listening.
    async def start(self) -> None:
        """Accept connections, always on the same port."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    # Imitates a stopped server.
    async def stop(self) -> None:
        """Cut every connection and refuse new ones."""
        if self._server is not None:
            self._server.close()
            self._server = None
        for client in list(self._clients):
            client.cancel()
        await asyncio.gather(*self._clients, return_exceptions=True)

    # Imitates a server that is reachable but does not answer.
    def freeze(self) -> None:
        """Hold back all data in both directions."""
        self._flowing.clear()

    # Ends the imitation of a frozen server.
    def unfreeze(self) -> None:
        """Let data pass again."""
        self._flowing.set()

    # Handles one client.
    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Connect a client to the real server until either side closes.

        Args:
            reader: Data from the client.
            writer: Data to the client.
        """
        task = asyncio.current_task()
        assert task is not None
        self._clients.add(task)
        target_writer = None
        try:
            target_reader, target_writer = await asyncio.open_connection(*self._target)
            copies = [
                asyncio.create_task(self._copy(reader, target_writer)),
                asyncio.create_task(self._copy(target_reader, writer)),
            ]
            try:
                await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for copy in copies:
                    copy.cancel()
                await asyncio.gather(*copies, return_exceptions=True)
        except asyncio.CancelledError:
            pass  # Expected when stop() cuts the connection.
        finally:
            writer.close()
            if target_writer is not None:
                target_writer.close()
            self._clients.discard(task)

    # Passes data in one direction.
    async def _copy(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Copy bytes until the sender closes.

        Args:
            reader: Where the data comes from.
            writer: Where it goes.
        """
        while data := await reader.read(65536):
            await self._flowing.wait()
            writer.write(data)
            await writer.drain()


# Provides a running proxy for one test.
@asynccontextmanager
async def open_proxy(host: str, port: int) -> AsyncIterator[TcpProxy]:
    """Start a proxy and always stop it afterwards.

    Args:
        host: Address of the real server.
        port: Port of the real server.

    Yields:
        The proxy, passing data on.
    """
    proxy = TcpProxy(host, port)
    await proxy.start()
    try:
        yield proxy
    finally:
        await proxy.stop()
