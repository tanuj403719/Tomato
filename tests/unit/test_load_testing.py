"""Tests of the load testing tools. A wrong tool would give wrong results."""

import asyncio
import json
import random
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from load_testing import environment, website
from load_testing.environment import (
    LoadTestError,
    check_target,
    create_settings,
    only_one_test,
    stop_leftover_processes,
)
from load_testing.http_client import ConnectionPool, EventParser, build_request
from load_testing.metrics import TIMEOUT, Histogram, Recorder
from load_testing.monitor import parse_cpu_time
from load_testing.profiles import PROFILES, Profile, Stage
from load_testing.runner import check_plan, read_logs
from load_testing.seeding import plan_orders
from load_testing.viewers import OVERVIEW_PAGE

# --- Statistics ---


# Checks the approximation against the exact result.
def test_percentiles_are_exact_to_about_one_percent() -> None:
    """The buckets of the histogram hardly change a percentile."""
    chance = random.Random(1)
    values = sorted(chance.lognormvariate(2, 1) for _ in range(5000))
    histogram = Histogram()
    for value in values:
        histogram.add(value)

    for percent in (50, 95, 99):
        exact = values[int(len(values) * percent / 100) - 1]
        assert histogram.percentile(percent) == pytest.approx(exact, rel=0.011)
    assert histogram.summary()["max"] == round(values[-1], 1)
    assert histogram.total == pytest.approx(sum(values))


# Checks the borders.
def test_histogram_with_no_or_one_value() -> None:
    """Without values there is no percentile, and nothing exceeds the maximum."""
    histogram = Histogram()
    assert histogram.percentile(95) is None
    assert histogram.summary()["mean"] is None
    histogram.add(0)
    histogram.add(7.03)
    assert histogram.percentile(99) == pytest.approx(7.03, rel=0.011)
    assert histogram.percentile(99) <= 7.03


# Checks that a refusal is not counted as a failure, and the reverse.
def test_expected_refusals_are_counted_separately() -> None:
    """A 409 is fine where it was announced, and a failure everywhere else."""
    recorder = Recorder()
    recorder.add_request("a", "accept", 200, 5, expected={409})
    recorder.add_request("a", "accept", 409, 5, expected={409})
    recorder.add_request("a", "accept", 503, 5, expected={409})
    recorder.add_request("a", "create", 409, 5)
    recorder.add_request("a", "create", TIMEOUT, 5000)

    requests = recorder.summary("a", 10)["requests"]

    assert requests["accept"]["succeeded"] == 1
    assert requests["accept"]["expected_rejections"] == 1
    assert requests["accept"]["unexpected_failures"] == 1
    assert requests["create"]["unexpected_failures"] == 2
    assert requests["create"]["timeouts"] == 1
    assert requests["accept"]["statuses"] == {"200": 1, "409": 1, "503": 1}
    assert recorder.failure_share("a") == 3 / 5
    assert recorder.failure_share("another stage") == 0


# Checks the format of ps.
@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0:01.50", 1.5), ("1:02.00", 62), ("01:02:03", 3723), ("2-00:00:01", 172801)],
)
def test_cpu_time_is_understood(text: str, seconds: float) -> None:
    """Hours and days are optional.

    Args:
        text: Output of ps.
        seconds: What it means.
    """
    assert parse_cpu_time(text) == seconds


# --- Profiles ---


# Checks that no profile only measures a lack of riders.
@pytest.mark.parametrize("name", PROFILES)
def test_every_profile_can_be_carried_by_its_riders(name: str) -> None:
    """The riders have enough places, except where overload is the purpose.

    Args:
        name: Name of the profile.
    """
    check_plan(PROFILES[name])


# Checks that the estimate is really used.
def test_too_few_riders_are_refused_unless_wanted() -> None:
    """100 streams and 60 moving orders do not fit into 30 places."""
    profile = PROFILES["peak"].adjusted(riders=10)
    with pytest.raises(LoadTestError, match="10 riders have 30 places"):
        check_plan(profile)
    check_plan(profile.replace(allow_overload=True))


# Checks the options of the command line.
def test_adjusting_keeps_the_shape_of_a_spike() -> None:
    """All stages change by the same factor."""
    profile = PROFILES["spike"].adjusted(seconds=160, orders_per_second=6)
    assert [stage.seconds for stage in profile.stages] == [40, 40, 80]
    assert [stage.orders_per_second for stage in profile.stages] == [0.3, 6, 0.3]
    assert profile.peak.riders == PROFILES["spike"].peak.riders


# Checks a value that cannot be scaled.
def test_adjusting_a_value_that_was_zero() -> None:
    """A load that did not exist gets the wanted value in every stage."""
    profile = Profile("", (Stage("a", 1, 1, 10, 0), Stage("b", 1, 1, 10, 0)))
    assert [s.streams for s in profile.adjusted(streams=5).stages] == [5, 5]


# Checks the seeded deliveries.
def test_prepared_orders_are_spread_evenly() -> None:
    """No rider gets more orders than the others, plus at most one."""
    riders = [uuid.uuid4() for _ in range(7)]
    people = [uuid.uuid4()]
    orders = plan_orders(20, people, people, riders)
    assert set(Counter(order.rider_id for order in orders).values()) == {2, 3}
    assert len({order.id for order in orders}) == 20


# --- Safety ---


# Checks that nobody else can get the load.
@pytest.mark.parametrize(
    "url", ["http://example.com", "http://192.168.1.10:8090", "http://127.0.0.1.nip.io"]
)
def test_other_computers_are_refused(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not even one request goes to another computer.

    Args:
        url: Address outside of this computer.
        monkeypatch: Pytest helper that undoes changes.
    """

    # Fails the test when it is called.
    def refuse(*_: Any, **__: Any) -> None:
        """Report a request."""
        pytest.fail("A request was sent")

    monkeypatch.setattr(environment.urllib.request, "urlopen", refuse)
    with pytest.raises(LoadTestError, match="only sent to this computer"):
        check_target(url)


# Provides a place for the files of the harness.
@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Replace the real secrets and process list.

    Args:
        tmp_path: Directory of the test.
        monkeypatch: Pytest helper that undoes changes.
    """
    secrets = {
        name: f"{name}-" + "x" * 32
        for name in ("marker", "postgres_password", "redis_password", "jwt", "webhook")
    }
    monkeypatch.setattr(environment, "load_secrets", lambda: secrets)
    monkeypatch.setattr(environment, "_PROCESSES_FILE", tmp_path / "processes.json")
    monkeypatch.setattr(environment, "STATE", tmp_path)
    return tmp_path


# Checks the second lock: another program on this computer.
async def test_other_local_servers_are_refused(state: Path) -> None:
    """The development API has another title, so it gets no load.

    Args:
        state: Replaces the real secrets.
    """

    # Answers like the development API.
    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Send an OpenAPI document with the usual title.

        Args:
            reader: Receives the request.
            writer: Sends the answer.
        """
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps({"info": {"title": "Tomato Live API"}}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n%b"
            % (len(body), body)
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        with pytest.raises(LoadTestError, match="not the API of the load tests"):
            await asyncio.to_thread(check_target, f"http://127.0.0.1:{port}")


# Checks where the programs of the load tests connect to.
def test_settings_never_point_to_the_development_servers(state: Path) -> None:
    """Database, ports and keys are those of the isolated environment.

    Args:
        state: Replaces the real secrets.
    """
    settings = create_settings("load-test", dispatch_offer_batch_size=3)
    url = settings.database_url.get_secret_value()
    assert url.endswith("@127.0.0.1:5444/tomato_load")
    assert ":6390/" in settings.redis_url.get_secret_value()
    assert settings.redis_key_prefix == "load-test"
    assert settings.dispatch_offer_batch_size == 3


# Checks the cleanup after a crash of the harness.
def test_only_own_leftover_processes_are_stopped(state: Path) -> None:
    """A process that merely has a known ID survives.

    Args:
        state: Directory for the process list.
    """
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    ours, foreign = (
        subprocess.Popen(command, start_new_session=True) for _ in range(2)
    )
    try:
        start = environment._get_start_time(ours.pid)
        (state / "processes.json").write_text(
            json.dumps(
                {
                    "api": [ours.pid, start],
                    "publisher": [foreign.pid, "Thu Jan  1 00:00:00 1970"],
                }
            )
        )
        assert stop_leftover_processes() == ["api"]
        assert ours.wait(5) < 0
        assert foreign.poll() is None
        assert stop_leftover_processes() == []
    finally:
        for process in (ours, foreign):
            process.kill()
            process.wait()


# Checks that results cannot be falsified by accident.
def test_only_one_test_can_run(state: Path) -> None:
    """A second one is refused, and the lock is free again afterwards.

    Args:
        state: Directory for the lock.
    """
    with (
        only_one_test(),
        pytest.raises(LoadTestError, match="Another load test is running"),
        only_one_test(),
    ):
        pass
    with only_one_test():
        pass


# --- HTTP ---


# Provides a small server.
@pytest.fixture
async def server() -> AsyncIterator[tuple[int, list[bytes]]]:
    """Answer with the path, slowly for ``/slow``, and close after ``/last``.

    Yields:
        The port, and a list that gets one entry per connection.
    """
    connections: list[bytes] = []

    # Handles one connection.
    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Answer requests until the client closes.

        Args:
            reader: Receives requests.
            writer: Sends answers.
        """
        connections.append(b"")
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                length = 0
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":")[1])
                await reader.readexactly(length)
                path = head.split(b" ")[1]
                if path == b"/slow":
                    await asyncio.sleep(0.3)
                status = b"404 Not Found" if path == b"/missing" else b"200 OK"
                end = b"Connection: close\r\n" if path == b"/last" else b""
                writer.write(
                    b"HTTP/1.1 %b\r\nContent-Length: %d\r\n%b\r\n%b"
                    % (status, len(path), end, path)
                )
                await writer.drain()
                if end:
                    break
        except asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        yield server.sockets[0].getsockname()[1], connections


# Checks the normal case.
async def test_connections_are_used_again(
    server: tuple[int, list[bytes]],
) -> None:
    """Requests one after another share a connection, simultaneous ones do not.

    Args:
        server: Port and list of connections.
    """
    port, connections = server
    pool = ConnectionPool("127.0.0.1", port)
    for path in ("/a", "/missing", "/b"):
        answer = await pool.request(build_request("POST", path, b"", b"{}"), 5)
        assert answer.body == path.encode()
        assert answer.status == (404 if path == "/missing" else 200)
    assert len(connections) == 1
    paths = [f"/{number}" for number in range(5)]
    answers = await asyncio.gather(
        *(pool.request(build_request("GET", path), 5) for path in paths)
    )
    # Each caller gets the answer to the own request.
    assert [answer.body.decode() for answer in answers] == paths
    assert len(connections) == 5
    pool.close()


# Checks the case in which a careless client mixes up answers.
async def test_late_answer_is_not_given_to_the_next_request(
    server: tuple[int, list[bytes]],
) -> None:
    """After a timeout, the connection is not used again.

    Args:
        server: Port and list of connections.
    """
    port, connections = server
    pool = ConnectionPool("127.0.0.1", port)
    with pytest.raises(TimeoutError):
        await pool.request(build_request("GET", "/slow"), 0.05)
    assert (await pool.request(build_request("GET", "/next"), 5)).body == b"/next"
    assert len(connections) == 2
    pool.close()


# Checks a server that ends the connection politely.
async def test_closed_connection_is_replaced(
    server: tuple[int, list[bytes]],
) -> None:
    """The next request does not fail because of it.

    Args:
        server: Port and list of connections.
    """
    port, connections = server
    pool = ConnectionPool("127.0.0.1", port)
    for path in ("/last", "/next"):
        answer = await pool.request(build_request("GET", path), 5)
        assert answer.body == path.encode()
    assert len(connections) == 2
    pool.close()


# Checks that the network may cut anywhere.
def test_events_are_understood_however_they_are_split() -> None:
    """Every way to cut the text into two parts gives the same events."""
    text = (
        b'event: snapshot\ndata: {"a": 1}\n\n: heartbeat\n\n'
        b'id: 7\nevent: status\ndata: {"b": "\\n"}\n\n'
    )
    expected = [("snapshot", {"a": 1}), ("heartbeat", None), ("status", {"b": "\n"})]
    for position in range(len(text)):
        events: list[tuple[str, Any]] = []
        parser = EventParser(lambda name, data, to=events: to.append((name, data)))
        parser.feed(text[:position])
        parser.feed(text[position:])
        assert events == expected


# --- Evaluation ---


# Checks what is taken from the logs.
def test_logs_are_summarised(tmp_path: Path) -> None:
    """Searches give durations, and warnings are counted by text.

    Args:
        tmp_path: Directory for the logs.
    """
    start = "2026-12-25 10:00:00,000 | "
    (tmp_path / "worker.log").write_text(
        f"{start}INFO     | app.x | Nearby search completed | riders=1 "
        "duration_ms=4.0\n"
        f"{start}INFO     | app.x | Nearby search completed | riders=0 "
        "duration_ms=6.0\n"
        + 2
        * f"{start}WARNING  | app.x | Redis unavailable, pausing | loop=a\n"
    )
    result = read_logs(tmp_path)
    assert result["rider_searches_ms"]["count"] == 2
    assert result["rider_searches_ms"]["mean"] == 5
    assert result["rider_searches_without_result"] == 1
    assert result["warnings_and_errors"] == {
        "worker: WARNING: Redis unavailable, pausing": 2
    }


# --- Extract for the website ---


# Checks that the website shows exactly what was measured.
def test_website_shows_the_measured_results() -> None:
    """The copy is up to date. If not, run ``python -m load_testing.website``."""
    assert (website.ROOT / website.TARGET).read_text() == website.render_extract()


# Checks that results of different computers are not mixed.
def test_extract_refuses_results_of_different_computers() -> None:
    """One description of the environment must fit all tests."""
    results = json.loads((website.ROOT / website.SOURCE).read_text())
    results["peak"]["machine"]["processor"] = "Another one"

    with pytest.raises(ValueError, match="different computers"):
        website.create_extract(results)


# Checks that the page of the demo scenarios tells the truth about failures.
def test_website_shows_the_measured_failures() -> None:
    """The copy is up to date. If not, run ``python -m load_testing.website``."""
    copy = (website.ROOT / website.FAILURES_TARGET).read_text()

    assert copy == website.render_failure_extract()


# Checks that a failure test cannot be described with the wrong computer.
def test_failure_extract_refuses_results_of_different_computers() -> None:
    """One description of the environment must fit all tests."""
    results = json.loads((website.ROOT / website.SOURCE).read_text())
    results["outages"]["machine"]["processor"] = "Another one"

    with pytest.raises(ValueError, match="different computers"):
        website.create_failure_extract(results)


# Checks that the simulated viewers do what real ones do.
def test_viewers_ask_what_the_website_asks() -> None:
    """The pauses and sizes are the same as in the code of the website."""
    folder = environment.ROOT / "frontend" / "src" / "features" / "operations"
    code = "".join(
        (folder / name).read_text()
        for name in ("useOperations.ts", "OperationsOverviewPage.tsx", "fleetPoints.ts")
    )
    (live, questions), (workers, _) = OVERVIEW_PAGE
    assert f"live: {live}_000, workers: {workers}_000" in code
    assert "RECENT_ENTRIES = 8;" in code
    assert "MAX_ORDERS_ON_MAP = 50;" in code
    assert [query for _, query in questions if "limit=" in query] == [
        "?status=PLACED&status=ACCEPTED&status=READY&status=PICKED_UP&limit=50",
        "?limit=8",
    ]
