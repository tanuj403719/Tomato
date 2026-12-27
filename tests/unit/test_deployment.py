"""Tests of the files with which the system is put on a public server.

They read these files and start no containers. Mistakes in them would otherwise be
noticed only on the server, where they are most expensive: an open database, a password
within an image, or a system that does not start.
"""

import re
import secrets
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from app.commands.check_settings import describe_problems, main
from app.core.config import Settings

ROOT = Path(__file__).parents[2]
TEMPLATE = (ROOT / ".env.production.example").read_text()
NGINX = (ROOT / "frontend" / "nginx.conf").read_text()
COMPOSE = yaml.safe_load((ROOT / "compose.production.yaml").read_text())
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]
# All containers with our own Python programs.
BACKEND = ("check", "migrate", "api", "publisher", "worker")


# Reads the template like Docker Compose does.
def read_template(*, is_filled_in: bool) -> dict[str, str]:
    """Return the variables of ``.env.production.example``.

    Args:
        is_filled_in: Whether each "change-me" is replaced with a random value, as the
            instructions demand.
    """
    values = dict(re.findall(r"^(\w+)=(.*)$", TEMPLATE, re.MULTILINE))
    if is_filled_in:
        return {
            name: secrets.token_hex(24) if value == "change-me" else value
            for name, value in values.items()
        }
    return values


# Replaces the environment of this process with that of a container.
def enter_container(
    monkeypatch: pytest.MonkeyPatch, service: str, values: dict[str, str]
) -> None:
    """Let ``Settings()`` see what a program in this container would see.

    Args:
        monkeypatch: Pytest helper that undoes the changes.
        service: Name of the container.
        values: Content of ``.env.production``.
    """
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    # Compose sets these afterwards, so they win.
    for name, value in SERVICES[service]["environment"].items():
        # ${NAME:?message} and ${NAME:-default}
        monkeypatch.setenv(
            name,
            re.sub(
                r"\$\{(\w+)(?::([?-])([^}]*))?\}",
                lambda found: values.get(found[1]) or found[3] * (found[2] == "-"),
                str(value),
            ),
        )
    monkeypatch.setitem(Settings.model_config, "env_file", None)


# Checks the first mistake that somebody will make.
def test_untouched_template_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With "change-me", the check fails, names the setting and shows no value."""
    enter_container(monkeypatch, "check", read_template(is_filled_in=False))

    assert main() == 1

    output = capsys.readouterr().err
    assert "JWT_SECRET: must have at least 32 characters" in output
    assert "change-me" not in output


# Checks that a mistake cannot hide behind another one.
@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("JWT_SECRET", "JWT_SECRET: must have at least 32 characters"),
        ("PAYMENT_WEBHOOK_SECRET", "PAYMENT_WEBHOOK_SECRET is a public example value"),
        ("POSTGRES_PASSWORD", "The password in DATABASE_URL is a public example value"),
        ("REDIS_PASSWORD", "The password in REDIS_URL is a public example value"),
        ("DEMO_ACCESS_CODE", "DEMO_ACCESS_CODE is a public example value"),
    ],
)
def test_every_forgotten_value_is_noticed(
    monkeypatch: pytest.MonkeyPatch, name: str, message: str
) -> None:
    """It is enough to forget a single one of them."""
    values = read_template(is_filled_in=True) | {name: "change-me"}
    enter_container(monkeypatch, "check", values)

    with pytest.raises(ValidationError) as error:
        Settings()

    assert describe_problems(error.value) == [message]


# Checks the template once it is filled in.
@pytest.mark.parametrize("service", BACKEND)
def test_filled_in_template_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    service: str,
) -> None:
    """Every program starts with it, in production mode, without the evaluator API."""
    values = read_template(is_filled_in=True)
    enter_container(monkeypatch, service, values)

    assert main() == 0
    assert "APP_ENV=production" in capsys.readouterr().out
    settings = Settings()
    assert settings.eval_api_enabled is False
    assert settings.app_debug is False
    assert settings.demo_cookie_secure is settings.operations_cookie_secure is True
    assert settings.dispatch_offer_batch_size == 3
    assert values["POSTGRES_PASSWORD"] in settings.database_url.get_secret_value()


# Checks that nobody can switch off the protection in the settings file.
def test_dangerous_settings_cannot_be_changed_in_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The values of the Compose file win over those of ``.env.production``."""
    dangerous = {"APP_ENV": "development", "EVAL_API_ENABLED": "true"}
    values = read_template(is_filled_in=True) | dangerous
    enter_container(monkeypatch, "api", values)

    settings = Settings()

    assert settings.app_env == "production"
    assert settings.eval_api_enabled is False


# Checks the names in the template.
def test_template_contains_only_known_names() -> None:
    """A misspelled name would silently have no effect."""
    compose = (ROOT / "compose.production.yaml").read_text()
    names = re.findall(r"^#?(\w+)=", TEMPLATE, re.MULTILINE)

    unknown = [
        name
        for name in names
        if name.lower() not in Settings.model_fields and f"${{{name}:" not in compose
    ]

    assert unknown == []


# Checks the development template in the same way.
def test_development_template_names_every_setting() -> None:
    """Each setting is explained there, and each name there exists."""
    text = (ROOT / ".env.example").read_text()
    names = {name.lower() for name in re.findall(r"^(\w+)=", text, re.MULTILINE)}
    only_for_compose = {
        "postgres_user",
        "postgres_password",
        "postgres_db",
        "postgres_port",
        "redis_password",
        "redis_port",
    }

    assert names - only_for_compose == set(Settings.model_fields)


# Checks who can be reached from the internet.
def test_only_nginx_is_public() -> None:
    """No other container has a port outside, and the databases have no way out."""
    assert [name for name, service in SERVICES.items() if "ports" in service] == ["web"]
    assert COMPOSE["networks"]["back"]["internal"] is True
    for name in ("postgres", "redis", "publisher", "worker", "migrate", "check"):
        assert SERVICES[name]["networks"] == ["back"], name
    assert SERVICES["web"]["networks"] == ["front"]


# Checks that the API believes nobody but Nginx.
def test_only_nginx_may_report_addresses() -> None:
    """The trusted network is the one that only Nginx and the API share.

    Uvicorn has a check of its own. It would believe everybody whom FORWARDED_ALLOW_IPS
    names, before our TRUSTED_PROXIES is asked, so it has to be off.
    """
    front = COMPOSE["networks"]["front"]["ipam"]["config"][0]["subnet"]
    assert SERVICES["api"]["environment"]["TRUSTED_PROXIES"] == front
    members = [name for name, s in SERVICES.items() if "front" in s["networks"]]
    assert sorted(members) == ["api", "web"]
    assert '"--no-proxy-headers"' in (ROOT / "Dockerfile").read_text()
    # Nginx replaces what a visitor has sent, instead of adding to it.
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in NGINX
    assert "proxy_set_header X-Forwarded-For $proxy_add" not in NGINX


# Checks that judges in one room do not lock each other out.
def test_a_full_house_may_share_one_address() -> None:
    """Nginx counts per address, and a whole building can have a single one.

    In its busiest moments, a demonstration sends about seven requests per second. All
    demonstrations that the template allows must fit into the limit of one address.
    """
    most = int(read_template(is_filled_in=True)["DEMO_MAX_ACTIVE_SESSIONS"])
    [rate] = re.findall(r"zone=requests:10m rate=(\d+)r/s;", NGINX)
    assert int(rate) >= 7 * most


# Checks the rights inside the containers.
@pytest.mark.parametrize("name", BACKEND)
def test_programs_run_without_rights(name: str) -> None:
    """Our programs are no administrators and cannot change their own files."""
    assert SERVICES[name]["read_only"] is True
    assert SERVICES[name]["cap_drop"] == ["ALL"]
    assert re.search(r"^USER 10001", (ROOT / "Dockerfile").read_text(), re.MULTILINE)


# Checks that everything comes back after a restart of the computer.
def test_programs_restart_and_logs_are_limited() -> None:
    """Programs that should always run start again, and logs cannot fill the disk."""
    for name, service in SERVICES.items():
        is_single_task = name in ("check", "migrate")
        assert service["restart"] == ("no" if is_single_task else "unless-stopped")
        assert is_single_task or "healthcheck" in service, name
        assert service["logging"]["options"]["max-size"], name


# Checks that only PostgreSQL itself can restart PostgreSQL.
@pytest.mark.parametrize(
    "path", ["compose.yaml", "load_testing/compose.yaml", "compose.production.yaml"]
)
def test_an_orphan_cannot_restart_postgresql(path: str) -> None:
    """PostgreSQL is not process 1 of its container, because that one adopts orphans.

    A health check that takes too long is cut off and leaves one. It ends with an error,
    and PostgreSQL would take that for a crash of its own and close all connections.
    """
    services = yaml.safe_load((ROOT / path).read_text())["services"]
    assert services["postgres"]["init"] is True


# Checks that limits in several places fit together.
def test_limits_of_nginx_and_the_api_agree() -> None:
    """Otherwise, requests would fail in one place that the other one allows."""
    limit = int(re.search(r"client_max_body_size (\d+)k;", NGINX)[1]) * 1024
    assert limit == Settings.model_fields["max_request_body_bytes"].default

    # Nginx must give up an unused connection first. A request could otherwise arrive in
    # the moment in which the API closes it, and the visitor would see an error.
    command = (ROOT / "Dockerfile").read_text()
    kept_by_api = int(re.search(r'"--timeout-keep-alive", "(\d+)"', command)[1])
    kept_by_nginx = int(re.search(r"\n +keepalive_timeout (\d+)s;", NGINX)[1])
    assert kept_by_nginx < kept_by_api

    # Several signs of life must fit into the time after which Nginx gives up.
    heartbeat = Settings.model_fields["tracking_heartbeat_seconds"].default
    tracking = NGINX.split("/track$ {")[1].split("}")[0]
    patience = int(re.search(r"proxy_read_timeout (\d+)s;", tracking)[1])
    assert patience >= 3 * heartbeat
    assert "proxy_buffering off;" in tracking


# Checks that the development server and Nginx pass on the same addresses.
def test_nginx_and_vite_forward_the_same_paths() -> None:
    """A path that works during development also works on the server."""
    vite = (ROOT / "frontend" / "vite.config.ts").read_text()
    pattern = re.compile(r"\^/\(([^)]+)\)")

    in_nginx = set(pattern.search(NGINX)[1].split("|"))
    in_vite = set(pattern.search(vite)[1].replace("\\\\", "\\").split("|"))

    assert in_nginx == in_vite == {"api", "health", "docs", r"openapi\.json"}


# Checks what Git and Docker may see.
def test_secrets_stay_out_of_git_and_images() -> None:
    """Private files are ignored, and the files that a server needs are not."""
    private = (
        ".env",
        ".env.production",
        "deploy/certificates/privkey.pem",
        "deploy/certificates/fullchain.pem",
        "backups/tomato.dump",
        "frontend/.env.local",
    )
    needed = (
        ".env.production.example",
        "compose.production.yaml",
        "Dockerfile",
        "frontend/Dockerfile",
        "frontend/nginx.conf",
        "deploy/postgres/create_application.sql",
        "deploy/certificates/.gitignore",
    )
    result = subprocess.run(
        ["git", "check-ignore", *private, *needed],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout.split() == list(private)
    assert all((ROOT / name).exists() for name in needed)

    # Everything is forbidden for the image, except the files that are named.
    rules = [
        line
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line and not line.startswith("#")
    ]
    allowed = {rule[1:] for rule in rules if rule.startswith("!")}
    assert rules[0] == "*"
    assert allowed == {"pyproject.toml", "uv.lock", "alembic.ini", "migrations", "app"}
    assert ".env*" in (ROOT / "frontend" / ".dockerignore").read_text().splitlines()
