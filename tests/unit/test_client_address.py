"""Tests of the address under which attempts are counted, with and without proxies."""

from ipaddress import ip_network

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.dependencies.client import ClientAddress
from app.main import create_app

PROXY = "172.20.0.5"
VISITOR = "203.0.113.7"
OTHER = "198.51.100.9"


# Builds an application with an endpoint that shows the result.
def create_mirror(settings: Settings, *proxies: str) -> FastAPI:
    """Return the real application with one more endpoint.

    Args:
        settings: Settings without a reachable database. None is needed.
        *proxies: Addresses or networks to trust.
    """
    networks = tuple(ip_network(proxy) for proxy in proxies)
    app = create_app(settings.model_copy(update={"trusted_proxies": networks}))

    # Answers with what the application would count.
    @app.get("/address")
    async def show_address(address: ClientAddress) -> str:
        """Return the address of the caller."""
        return address

    return app


# Sends one request from a given address.
async def ask(app: FastAPI, sender: str, *forwarded: str) -> str:
    """Return the address that the application has recognised.

    Args:
        app: Application of ``create_mirror``.
        sender: Address that opens the connection.
        *forwarded: Values for the ``X-Forwarded-For`` header, one header for each.
    """
    transport = ASGITransport(app=app, client=(sender, 50000))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/address", headers=[("X-Forwarded-For", value) for value in forwarded]
        )
    return response.json()


# Checks the notation.
@pytest.mark.parametrize(
    ("sender", "expected"),
    [
        (VISITOR, VISITOR),
        # One household has a whole network of these.
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        (f"::ffff:{VISITOR}", VISITOR),
        # For example a connection through a file instead of a network.
        ("no-address", "unknown"),
    ],
)
async def test_addresses_are_written_uniformly(
    unreachable_settings: Settings, sender: str, expected: str
) -> None:
    """All addresses of one household count as one."""
    assert await ask(create_mirror(unreachable_settings), sender) == expected


# Checks the case without a proxy.
async def test_without_trusted_proxies_the_header_is_ignored(
    unreachable_settings: Settings,
) -> None:
    """Nobody can choose the address under which they are counted."""
    app = create_mirror(unreachable_settings)

    assert await ask(app, VISITOR, OTHER) == VISITOR


# Checks who is believed behind a proxy.
@pytest.mark.parametrize(
    ("sender", "forwarded", "expected"),
    [
        # The proxy reports the visitor.
        (PROXY, [VISITOR], VISITOR),
        # A visitor has invented an address. The proxy has added the real one.
        (PROXY, [f"{OTHER}, {VISITOR}"], VISITOR),
        (PROXY, [OTHER, VISITOR], VISITOR),
        # The visitor pretends that another proxy has forwarded the request.
        (PROXY, [f"{OTHER}, {VISITOR}, {PROXY}"], VISITOR),
        # Somebody has reached the application without the proxy.
        (OTHER, [VISITOR], OTHER),
        # The proxy itself asks, for example for a health check.
        (PROXY, [], PROXY),
    ],
)
async def test_only_a_trusted_proxy_can_report_the_visitor(
    unreachable_settings: Settings, sender: str, forwarded: list[str], expected: str
) -> None:
    """The header counts only if it comes from our own proxy."""
    app = create_mirror(unreachable_settings, "172.20.0.0/16")

    assert await ask(app, sender, *forwarded) == expected


# Checks a single address instead of a network.
async def test_a_single_proxy_can_be_trusted(unreachable_settings: Settings) -> None:
    """Its neighbour is not trusted."""
    app = create_mirror(unreachable_settings, PROXY)

    assert await ask(app, PROXY, VISITOR) == VISITOR
    assert await ask(app, "172.20.0.6", VISITOR) == "172.20.0.6"
