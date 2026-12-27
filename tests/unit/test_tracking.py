"""Tests of the parts of live tracking that need neither PostgreSQL nor Redis."""

import asyncio
import json
import signal
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import FrameType
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import Settings
from app.core.shutdown import notice_stop_signals
from app.core.sse import HEARTBEAT, EventStreamResponse, format_event
from app.models.enums import DispatchStatus, OrderStatus, PaymentStatus
from app.repositories.tracking_pubsub import (
    TrackingSubscription,
    order_channel,
    rider_channel,
)
from app.schemas.tracking import StreamClosed, TrackingProblem, TrackingState
from app.services.tracking import stream_events
from app.services.tracking_gateway import TrackingClient
from app.services.tracking_notifier import TrackingNotifier


# Builds a state.
def make_state(**overrides: Any) -> TrackingState:
    """Return the state of an order that is READY.

    Args:
        **overrides: Values that replace the defaults.
    """
    values = {
        "order_id": uuid.UUID(int=1),
        "status": OrderStatus.READY,
        "payment_status": PaymentStatus.SUCCEEDED,
        "dispatch_status": DispatchStatus.SEARCHING,
        "rider_id": None,
        "rider_location": None,
        "rider_online": None,
        "cancellation_reason": None,
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    return TrackingState(**(values | overrides))


# Starts a stream without a server.
def start_stream(
    client: TrackingClient, seconds: float = 60, heartbeat: float = 60, **state: Any
) -> AsyncIterator[str]:
    """Return the events of a stream.

    Args:
        client: Mailbox of the stream.
        seconds: Time until the token ends.
        heartbeat: Longest silence.
        **state: Values of the first state.
    """
    return stream_events(client, make_state(**state), time.time() + seconds, heartbeat)


# Provides a mailbox.
@pytest.fixture
def client() -> TrackingClient:
    """Return an empty mailbox."""
    return TrackingClient(uuid.UUID(int=1))


# --- Format ---


# Checks the text of an event.
def test_event_format() -> None:
    """An event has a name, one line of JSON and an empty line."""
    lines = format_event("snapshot", make_state()).split("\n")

    assert lines[0] == "event: snapshot"
    assert json.loads(lines[1].removeprefix("data: "))["status"] == "READY"
    assert lines[2:] == ["", ""]


# Checks the promise that a state contains nothing else.
def test_state_has_exactly_the_documented_fields() -> None:
    """No address, no name and no internal value can slip in."""
    assert set(make_state().model_dump()) == {
        "order_id",
        "status",
        "payment_status",
        "dispatch_status",
        "rider_id",
        "rider_location",
        "rider_online",
        "cancellation_reason",
        "updated_at",
    }


# Checks the names of the channels.
def test_channel_names() -> None:
    """The prefix keeps tests and development apart."""
    some_id = uuid.UUID(int=7)

    assert order_channel("tomato", some_id) == f"tomato:tracking:order:{some_id}"
    assert rider_channel("tomato", some_id) == f"tomato:tracking:rider:{some_id}"


# --- Events of a stream ---


# Checks the sequence of an ordinary stream.
async def test_stream_ends_with_the_delivery(client: TrackingClient) -> None:
    """The final state is sent as "completed", and then the stream is over."""
    stream = start_stream(client)

    assert (await anext(stream)).startswith("event: snapshot\n")
    client.put(make_state(status=OrderStatus.PICKED_UP))
    assert (await anext(stream)).startswith("event: tracking_update\n")
    client.put(make_state(status=OrderStatus.DELIVERED))
    assert (await anext(stream)).startswith("event: completed\n")
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


# Checks orders about which nothing will change.
@pytest.mark.parametrize("status", [OrderStatus.DELIVERED, OrderStatus.CANCELLED])
async def test_finished_order_ends_at_once(
    client: TrackingClient, status: OrderStatus
) -> None:
    """The state is sent, and the stream does not wait for anything."""
    events = [event async for event in start_stream(client, status=status)]

    assert [event.split("\n")[0] for event in events] == [
        "event: snapshot",
        "event: completed",
    ]


# Checks that a stream is not a way to stay logged in.
async def test_stream_ends_with_the_token(client: TrackingClient) -> None:
    """The end comes on time, although heartbeats are rare."""
    async with asyncio.timeout(1):
        events = [event async for event in start_stream(client, seconds=0.2)]

    assert events[-1] == 'event: closed\ndata: {"reason":"token_expired"}\n\n'


# Checks that activity does not hide the end of a token.
async def test_stream_ends_with_the_token_despite_updates(
    client: TrackingClient,
) -> None:
    """New events all the time do not keep a stream open."""

    # Creates changes without a pause.
    async def keep_changing() -> None:
        """Put a different state into the mailbox every few milliseconds."""
        for number in range(1000):
            client.put(make_state(updated_at=datetime.fromtimestamp(number, UTC)))
            await asyncio.sleep(0.005)

    changes = asyncio.create_task(keep_changing())
    async with asyncio.timeout(2):
        events = [event async for event in start_stream(client, seconds=0.2)]
    changes.cancel()

    assert len(events) > 5
    assert "token_expired" in events[-1]


# Checks the signs of life.
async def test_silence_is_filled_with_heartbeats(client: TrackingClient) -> None:
    """Heartbeats are comments, so clients ignore them."""
    stream = start_stream(client, heartbeat=0.02)
    await anext(stream)

    assert [await anext(stream) for _ in range(3)] == [": heartbeat\n\n"] * 3
    client.put(make_state(status=OrderStatus.PICKED_UP))
    assert "PICKED_UP" in await anext(stream)


# Checks a temporary problem.
async def test_problem_does_not_end_the_stream(client: TrackingClient) -> None:
    """The customer is told once, and then gets the state even if it is the same."""
    client.put(make_state())
    await client.get()
    stream = start_stream(client, heartbeat=0.02)
    await anext(stream)

    client.put(TrackingProblem())
    assert "tracking_unavailable" in await anext(stream)
    client.put(TrackingProblem())
    assert await anext(stream) == HEARTBEAT
    client.put(make_state())
    assert (await anext(stream)).startswith("event: tracking_update\n")


# --- Mailbox ---


# Checks what happens with a slow client.
async def test_mailbox_keeps_only_the_newest_event(client: TrackingClient) -> None:
    """A thousand changes need as much memory as one."""
    for number in range(1000):
        client.put(make_state(updated_at=datetime.fromtimestamp(number, UTC)))

    assert (await client.get()).updated_at == datetime.fromtimestamp(999, UTC)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client.get(), 0.05)


# Checks that unchanged states are not sent.
async def test_mailbox_ignores_equal_states(client: TrackingClient) -> None:
    """The regular refresh is invisible as long as nothing changes."""
    client.put(make_state())
    await client.get()
    client.put(make_state())

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(client.get(), 0.05)


# Checks that the end cannot be overwritten.
async def test_nothing_follows_the_end(client: TrackingClient) -> None:
    """A state that is finished during the shutdown does not replace the end."""
    client.put(StreamClosed(reason="server_shutdown"))
    client.put(make_state())

    assert isinstance(await client.get(), StreamClosed)


# --- Response ---


# Runs a response without a server.
async def run_response(response: EventStreamResponse, send: Any, receive: Any) -> None:
    """Call a response the way Uvicorn does.

    Args:
        response: Response to run.
        send: Takes the parts of the response.
        receive: Reports a disconnect.
    """
    scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
    async with asyncio.timeout(3):
        await response(scope, receive, send)


# Produces events forever.
async def endless_events() -> AsyncIterator[str]:
    """Yield heartbeats without an end."""
    while True:
        yield HEARTBEAT
        await asyncio.sleep(0.01)


# Checks the cleanup in every situation.
@pytest.mark.parametrize("situation", ["disconnect", "stuck", "broken", "cancelled"])
async def test_response_always_cleans_up(situation: str) -> None:
    """The place in the gateway is given back exactly once.

    Args:
        situation: What ends the response.
    """
    on_close = Mock()
    is_stuck = situation == "stuck"

    # Imitates the network.
    async def send(_message: Any) -> None:
        """Take a message, wait forever, or fail.

        Args:
            _message: Not needed.
        """
        if is_stuck:
            await asyncio.Event().wait()
        if situation == "broken":
            raise RuntimeError("broken")

    # Imitates the client.
    async def receive() -> dict[str, str]:
        """Report a disconnect immediately, or never."""
        if situation != "disconnect":
            await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    response = EventStreamResponse(endless_events(), on_close, 0.1)
    task = asyncio.create_task(run_response(response, send, receive))
    if situation == "cancelled":
        await asyncio.sleep(0.05)
        task.cancel()
    [result] = await asyncio.gather(task, return_exceptions=True)

    assert on_close.call_count == 1
    if situation in ("disconnect", "stuck"):
        assert result is None


# Checks the headers.
def test_response_headers() -> None:
    """Nobody may store the events or hold them back."""
    headers = EventStreamResponse(endless_events(), Mock(), 1).headers

    assert headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-store"
    assert headers["x-accel-buffering"] == "no"


# --- Notifications ---


# Checks that notifications can never do harm.
@pytest.mark.parametrize("problem", ["refused", "frozen"])
async def test_notifier_never_fails(
    problem: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The change is already committed, so an error must stay without effect.

    Args:
        problem: How Redis fails.
        caplog: Collected log messages.
    """

    # Imitates Redis.
    async def fail(_order_id: uuid.UUID) -> None:
        """Raise an error, or never answer.

        Args:
            _order_id: Not needed.
        """
        if problem == "refused":
            raise RedisConnectionError("secret-host refused")
        await asyncio.Event().wait()

    notifier = TrackingNotifier(Mock(publish_order_change=fail), 0.1)
    async with asyncio.timeout(1):
        await notifier.order_changed(uuid.UUID(int=1))

    assert "Tracking notification not sent" in caplog.messages
    assert "secret-host" not in caplog.text


# Checks connections that died without a sign.
async def test_silent_subscription_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """A PING without an answer counts as a broken connection.

    Args:
        monkeypatch: Pytest helper that undoes changes.
    """
    monkeypatch.setattr("app.repositories.tracking_pubsub._PING_SECONDS", 0.01)
    pubsub = AsyncMock()
    pubsub.get_message.return_value = None
    subscription = TrackingSubscription(Mock(pubsub=Mock(return_value=pubsub)))

    await asyncio.sleep(0.02)
    assert await subscription.receive(0) is None
    assert pubsub.ping.await_count == 1
    await asyncio.sleep(0.02)
    with pytest.raises(RedisConnectionError):
        await subscription.receive(0)


# --- Stop signals ---


# Checks that streams hear about the end of the process.
async def test_stop_signal_is_noticed_and_passed_on() -> None:
    """Both our callback and the original handler run, and all is restored."""
    callback, original = Mock(), Mock()

    # Takes the place of Uvicorn's handler.
    def handle(number: int, _frame: FrameType | None) -> None:
        """Remember the signal.

        Args:
            number: The signal.
            _frame: Not needed.
        """
        original(number)

    before = signal.signal(signal.SIGTERM, handle)
    try:
        with notice_stop_signals(callback):
            signal.raise_signal(signal.SIGTERM)
            await asyncio.sleep(0)
            callback.assert_called_once_with()
            original.assert_called_once_with(signal.SIGTERM)
        assert signal.getsignal(signal.SIGTERM) is handle
    finally:
        signal.signal(signal.SIGTERM, before)


# Checks two applications whose lifetimes overlap.
async def test_stop_signal_handlers_can_overlap() -> None:
    """An application that has ended is not called any more, the other one is."""
    first, second = Mock(), Mock()
    before = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        outer, inner = notice_stop_signals(first), notice_stop_signals(second)
        outer.__enter__()
        inner.__enter__()
        # Not in reverse order, as it happens with separate tasks.
        outer.__exit__(None, None, None)
        signal.raise_signal(signal.SIGTERM)
        await asyncio.sleep(0)
        assert (first.call_count, second.call_count) == (0, 1)
        inner.__exit__(None, None, None)
        signal.raise_signal(signal.SIGTERM)
        await asyncio.sleep(0)
        assert (first.call_count, second.call_count) == (0, 1)
    finally:
        signal.signal(signal.SIGTERM, before)


# --- Settings ---


# Checks that dangerous values are refused.
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("tracking_heartbeat_seconds", 0),
        ("tracking_heartbeat_seconds", 60),
        ("tracking_refresh_interval_seconds", 0.1),
        ("tracking_operation_timeout_seconds", 0),
        ("tracking_notify_timeout_seconds", 10),
        ("tracking_max_streams", 0),
        ("db_command_timeout_seconds", 0),
        ("redis_max_connections", 1),
    ],
)
def test_invalid_settings_are_refused(
    unreachable_settings: Settings, name: str, value: float
) -> None:
    """The application does not start with a value that cannot work.

    Args:
        unreachable_settings: Valid settings.
        name: Setting to change.
        value: Invalid value.
    """
    with pytest.raises(ValidationError, match=name):
        Settings(_env_file=None, **(unreachable_settings.model_dump() | {name: value}))
