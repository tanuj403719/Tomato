"""Tests of the logging setup."""

import logging
from collections.abc import Iterator

import pytest

from app.core.logging import configure_logging


# Undoes what a test changes.
@pytest.fixture(autouse=True)
def restore_loggers() -> Iterator[None]:
    """Give every logger back the state it had before the test."""
    loggers = [logging.getLogger(), logging.getLogger("uvicorn.access")]
    states = [(log, log.handlers[:], log.propagate, log.level) for log in loggers]
    yield
    for log, handlers, propagate, level in states:
        log.handlers, log.propagate = handlers, propagate
        log.setLevel(level)


# Checks that every program writes the same kind of lines.
def test_details_are_added_to_the_line(capsys: pytest.CaptureFixture[str]) -> None:
    """Values from ``extra`` appear as key=value behind the message."""
    configure_logging("INFO")

    logging.getLogger("example").info("Order assigned", extra={"order_id": 7})

    assert "INFO     | example | Order assigned | order_id=7" in capsys.readouterr().err


# Checks the option of the production image.
@pytest.mark.parametrize("is_wanted", [True, False])
def test_access_log_stays_as_uvicorn_was_started(
    capsys: pytest.CaptureFixture[str], is_wanted: bool
) -> None:
    """After "--no-access-log", our own setup must not switch it on again.

    Uvicorn decides by ``hasHandlers()`` whether it writes a line for each request.
    """
    access = logging.getLogger("uvicorn.access")
    access.handlers = [logging.StreamHandler()] if is_wanted else []
    access.propagate = False

    configure_logging("INFO")
    # A second time, as in tests that create several applications.
    configure_logging("INFO")

    assert access.hasHandlers() is is_wanted
    access.info("GET /health")
    assert capsys.readouterr().err.count("GET /health") == int(is_wanted)
