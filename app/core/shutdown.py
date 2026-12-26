"""Early notice that the server is about to stop."""

import asyncio
import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType


# Calls a function as soon as the process is asked to stop.
@contextmanager
def notice_stop_signals(callback: Callable[[], None]) -> Iterator[None]:
    """Run ``callback`` when Ctrl+C (SIGINT) or SIGTERM arrives.

    Uvicorn first waits until all responses are complete, and only then runs our
    shutdown code. A response that never ends by itself would block it forever.
    So such responses have to be told earlier.

    The original handler still runs. Nothing changes about how the server stops.

    Args:
        callback: Ordinary function. It runs inside the event loop.

    Yields:
        None. The original handlers are restored afterwards.
    """
    # Python allows signal handlers only in the main thread.
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    loop = asyncio.get_running_loop()
    # Without a handler, the signal ends the process at once: nothing to notice.
    originals = {
        number: handler
        for number in (signal.SIGINT, signal.SIGTERM)
        if callable(handler := signal.getsignal(number))
    }

    is_active = True

    # Takes the place of the original handler.
    def handle(number: int, frame: FrameType | None) -> None:
        """Schedule the callback, then do what would have happened anyway.

        Args:
            number: Signal that arrived.
            frame: Place where the program was interrupted.
        """
        # A signal can arrive in the middle of anything. This only leaves a note
        # for the event loop.
        if is_active:
            loop.call_soon_threadsafe(callback)
        originals[number](number, frame)

    for number in originals:
        signal.signal(number, handle)
    try:
        yield
    finally:
        is_active = False
        for number, handler in originals.items():
            # Someone else may have put a handler on top of ours. It still calls
            # ours, which from now on only passes the signal on.
            if signal.getsignal(number) is handle:
                signal.signal(number, handler)
