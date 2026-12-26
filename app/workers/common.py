"""Parts shared by the background workers."""

import asyncio
import signal


# Waits, but wakes up at once when the worker should stop.
async def pause(
    stop: asyncio.Event, seconds: float, wake: asyncio.Event | None = None
) -> None:
    """Sleep until the time is over, or ``stop`` or ``wake`` is set.

    Args:
        stop: Set when the worker should end.
        seconds: Longest time to wait.
        wake: Set when there is new work. It is cleared here, before the caller
            looks for work. So a signal during the last round is not lost: this
            pause ends at once.
    """
    events = [stop] if wake is None else [stop, wake]
    waiting = [asyncio.ensure_future(event.wait()) for event in events]
    try:
        await asyncio.wait(
            waiting, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for task in waiting:
            task.cancel()
    if wake is not None:
        wake.clear()


# Turns signals of the operating system into a polite request.
def stop_on_signals() -> asyncio.Event:
    """Listen for Ctrl+C (SIGINT) and SIGTERM.

    By default, these signals would interrupt the program at any point. Here they
    only set a flag, so current work can be finished first.

    Returns:
        A flag that is set when one of the signals arrives.
    """
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signal_number, stop.set)
    return stop
