"""Checks a running server from outside, like a visitor or an attacker would see it.

    python3 deploy/check_server.py https://demo.example.com

It needs nothing but Python, changes nothing on the server, and needs no code or
password. For a trial on your own computer, with a certificate that nobody has signed:

    python3 deploy/check_server.py https://127.0.0.1:8443 --http-port 8080 --insecure
"""

import argparse
import json
import re
import socket
import ssl
import sys
import time
from collections.abc import Callable
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from urllib.parse import urlsplit

_TIMEOUT_SECONDS = 10
# Ports of PostgreSQL, Redis and the API. Only Nginx may be reachable.
_PRIVATE_PORTS = (5432, 5434, 6379, 8000)


# Knows how to reach the server.
class Server:
    """The server that is checked.

    Attributes:
        host: Name or address of the server.
        is_local: Whether it runs on this computer.
    """

    # Remembers the address.
    def __init__(self, url: str, http_port: int, *, insecure: bool) -> None:
        """Prepare the checks.

        Args:
            url: Address of the website, starting with https://.
            http_port: Port without encryption.
            insecure: Accept a certificate that nobody has signed.
        """
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise SystemExit("The address must start with https://")
        self.host = parts.hostname
        self.is_local = self.host in ("127.0.0.1", "localhost")
        self._port = parts.port or 443
        self._http_port = http_port
        self._context = ssl.create_default_context()
        if insecure:
            self._context.check_hostname = False
            self._context.verify_mode = ssl.CERT_NONE

    # Sends one request.
    def request(
        self,
        path: str,
        method: str = "GET",
        body: bytes | None = None,
        *,
        encrypted: bool = True,
        headers: dict[str, str] | None = None,
    ) -> tuple[HTTPResponse, str]:
        """Return the answer and its text. Redirects are not followed.

        Args:
            path: For example ``/health``.
            method: HTTP method.
            body: What to send.
            encrypted: False uses HTTP.
            headers: Additional headers.
        """
        if encrypted:
            connection: HTTPConnection = HTTPSConnection(
                self.host, self._port, timeout=_TIMEOUT_SECONDS, context=self._context
            )
        else:
            connection = HTTPConnection(
                self.host, self._http_port, timeout=_TIMEOUT_SECONDS
            )
        connection.request(method, path, body, headers or {})
        answer = connection.getresponse()
        text = answer.read().decode("utf-8", "replace")
        connection.close()
        return answer, text

    # Looks at the certificate.
    def read_certificate_days(self) -> int:
        """Return how many days the certificate is still valid.

        Raises:
            ssl.SSLError: If browsers would not trust it.
        """
        address = (self.host, self._port)
        with (
            socket.create_connection(address, _TIMEOUT_SECONDS) as plain,
            self._context.wrap_socket(plain, server_hostname=self.host) as secure,
        ):
            expires_at = ssl.cert_time_to_seconds(secure.getpeercert()["notAfter"])
        return int((expires_at - time.time()) / 86_400)

    # Tries to connect to a port.
    def is_open(self, port: int) -> bool:
        """Return whether a program answers on this port.

        Args:
            port: Number of the port.
        """
        try:
            socket.create_connection((self.host, port), 3).close()
        except OSError:
            return False
        return True


# Checks the way to the encrypted website.
def check_redirect(server: Server) -> str:
    """HTTP only leads to HTTPS."""
    answer, _ = server.request("/customer?a=1", encrypted=False)
    target = answer.headers["Location"] or ""
    assert answer.status == 301, f"status {answer.status}"
    assert target.startswith("https://"), f"leads to {target}"
    assert target.endswith("/customer?a=1"), f"loses the path: {target}"
    return "301"


# Checks the certificate.
def check_certificate(server: Server) -> str:
    """Browsers trust the certificate."""
    days = server.read_certificate_days()
    assert days >= 14, f"only {days} days left, is the renewal working?"
    return f"valid for {days} days"


# Checks the start page and its headers.
def check_page(server: Server) -> str:
    """The website is delivered, protected, and never kept too long."""
    answer, text = server.request("/")
    policy = answer.headers["Content-Security-Policy"] or ""
    assert answer.status == 200 and '<div id="root">' in text, f"{answer.status}"
    assert "script-src 'self';" in policy, "no Content-Security-Policy"
    assert "frame-ancestors 'none'" in policy, "other websites may embed it"
    assert answer.headers["Cache-Control"] == "no-cache", "start page is cached"
    assert "max-age=" in (answer.headers["Strict-Transport-Security"] or ""), "HSTS"
    assert answer.headers["X-Content-Type-Options"] == "nosniff", "nosniff"
    assert not re.search(r"\d", answer.headers["Server"] or ""), "shows its version"
    return "all headers are there"


# Checks addresses that only React knows.
def check_direct_links(server: Server) -> str:
    """Every page can be opened directly and reloaded."""
    _, start_page = server.request("/")
    paths = ("/customer/orders/1", "/restaurant", "/rider", "/operations/scenarios")
    for path in paths:
        answer, text = server.request(path)
        assert answer.status == 200 and text == start_page, path
    return f"{len(paths)} addresses"


# Checks the files with a checksum in their name.
def check_assets(server: Server) -> str:
    """Scripts are kept by browsers, compressed, and reported if they are missing."""
    _, page = server.request("/")
    paths = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page)
    assert paths, "the page has no scripts"
    for path in paths:
        answer, _ = server.request(path, headers={"Accept-Encoding": "gzip"})
        assert answer.status == 200, path
        assert "immutable" in (answer.headers["Cache-Control"] or ""), path
        assert answer.headers["Content-Encoding"] == "gzip", f"{path} is not compressed"
    answer, _ = server.request("/assets/missing-12345678.js")
    assert answer.status == 404, "a missing script is answered with a page"
    assert answer.headers["Cache-Control"] is None, "the 404 is cached"
    return f"{len(paths)} files"


# Checks the programs behind Nginx.
def check_health(server: Server) -> str:
    """The API, PostgreSQL and Redis work."""
    answer, text = server.request("/health")
    assert answer.status == 200, f"status {answer.status}: {text[:200]}"
    return "healthy"


# Checks the documentation of the API.
def check_documentation(server: Server) -> str:
    """Swagger UI is there, with its own protection."""
    answer, text = server.request("/docs")
    policies = answer.headers.get_all("Content-Security-Policy") or []
    assert answer.status == 200 and "swagger-ui" in text, f"status {answer.status}"
    assert len(policies) == 1, "two policies would block each other's exceptions"
    assert server.request("/redoc")[1] == server.request("/")[1], "/redoc exists"
    return "/docs"


# Checks what must not exist on a public server.
def check_evaluator_api(server: Server) -> str:
    """Nobody can create actors and tokens without a login."""
    answer, _ = server.request("/api/eval/actors", "POST", b"{}")
    assert answer.status == 404, f"status {answer.status}"
    _, description = server.request("/openapi.json")
    assert "/api/eval/actors" not in json.loads(description)["paths"], "it is listed"
    return "404"


# Checks that data needs a login.
def check_login(server: Server) -> str:
    """Without a token, a session or a code, there is no data."""
    protected = ("/api/orders", "/api/demo/restaurants", "/api/demo/operations/riders")
    for path in protected:
        answer, _ = server.request(path)
        assert answer.status == 401, f"{path}: status {answer.status}"
    answer, _ = server.request("/api/operations/system")
    assert answer.status in (401, 404), f"operators: status {answer.status}"
    return "401"


# Checks the limit for large requests.
def check_body_limit(server: Server) -> str:
    """A large request is refused before it reaches the API."""
    answer, _ = server.request("/api/payments/webhook", "POST", b"x" * 70_000)
    assert answer.status == 413, f"status {answer.status}"
    return "413"


# Checks the other programs.
def check_ports(server: Server) -> str:
    """PostgreSQL, Redis and the API cannot be reached directly."""
    if server.is_local:
        return "skipped: on this computer, other programs may use these ports"
    found = [port for port in _PRIVATE_PORTS if server.is_open(port)]
    assert not found, f"open: {found}"
    return "closed"


_CHECKS: tuple[Callable[[Server], str], ...] = (
    check_redirect,
    check_certificate,
    check_page,
    check_direct_links,
    check_assets,
    check_health,
    check_documentation,
    check_evaluator_api,
    check_login,
    check_body_limit,
    check_ports,
)


# Runs all checks.
def main() -> int:
    """Print one line for each check.

    Returns:
        0 if everything is as it should be, otherwise 1.
    """
    parser = argparse.ArgumentParser(description="Check a running server from outside.")
    parser.add_argument("url", help="address of the website, for example https://…")
    parser.add_argument("--http-port", type=int, default=80)
    parser.add_argument(
        "--insecure", action="store_true", help="accept a certificate made by yourself"
    )
    options = parser.parse_args()
    server = Server(options.url, options.http_port, insecure=options.insecure)
    failures = 0
    for check in _CHECKS:
        if check is check_certificate and options.insecure:
            continue
        # One failed check must not hide the results of the others.
        try:
            result = check(server)
        except (AssertionError, OSError, ValueError) as error:
            failures += 1
            print(f"FAILED  {check.__doc__}  {error or type(error).__name__}")
        else:
            print(f"ok      {check.__doc__}  ({result})")
    print(f"{failures} of the checks failed" if failures else "Everything is fine")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
