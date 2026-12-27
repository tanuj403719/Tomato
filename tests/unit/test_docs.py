"""Tests of the page /docs."""

import base64
import hashlib
import re

from app.core.config import Settings
from app.main import create_app
from tests.helpers import open_client
from tests.unit.test_config import PRODUCTION


# Checks that no foreign code can run on our page.
async def test_code_of_others_is_pinned_and_checked(
    unreachable_settings: Settings,
) -> None:
    """Every file from another server has an exact version and a checksum."""
    async with open_client(create_app(unreachable_settings)) as client:
        page = (await client.get("/docs")).text

    foreign = re.findall(r"<(?:script|link)[^>]*https?://[^>]*>", page)
    assert len(foreign) == 2
    for tag in foreign:
        assert re.search(r"swagger-ui-dist@\d+\.\d+\.\d+/", tag)
        assert re.search(r'integrity="sha384-[A-Za-z0-9+/=]{64}"', tag)
        assert 'crossorigin="anonymous"' in tag


# Checks the rules for the browser.
async def test_only_our_own_script_may_run_within_the_page(
    unreachable_settings: Settings,
) -> None:
    """The policy names the checksum of the script that starts Swagger UI."""
    async with open_client(create_app(unreachable_settings)) as client:
        response = await client.get("/docs")

    [script] = re.findall(r"<script>(.*?)</script>", response.text, re.DOTALL)
    checksum = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    policy = response.headers["Content-Security-Policy"]
    script_rule = next(
        rule for rule in policy.split("; ") if rule.startswith("script-src")
    )
    assert f"'sha256-{checksum}'" in script_rule
    assert "unsafe" not in script_rule
    assert "frame-ancestors 'none'" in policy


# Checks what a public server offers.
async def test_the_unchecked_page_does_not_exist_in_production() -> None:
    """/redoc loads code without a checksum, so it is for development only."""
    app = create_app(Settings(_env_file=None, **PRODUCTION))
    async with open_client(app) as client:
        assert (await client.get("/redoc")).status_code == 404
        assert (await client.get("/docs")).status_code == 200
        paths = (await client.get("/openapi.json")).json()["paths"]

    # Nor do the endpoints that hand out tokens without any login.
    assert not [path for path in paths if path.startswith("/api/eval")]
