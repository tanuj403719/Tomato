"""The isolated copy of the system: containers, databases and processes.

Everything that is started here belongs to load tests alone:

- containers of the Compose project ``tomato-load``, on ports of their own
- passwords and signing secrets that are random and used nowhere else
- API, publisher and dispatch worker as separate processes on 127.0.0.1

``.env`` and the development containers are never used.
"""

import fcntl
import json
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import asyncpg
from pydantic import SecretStr

from app.core.config import Settings
from load_testing.seeding import create_history

PROJECT = "tomato-load"
POSTGRES_PORT = 5444
REDIS_PORT = 6390
API_PORT = 8090
DATABASE = "tomato_load"
TEMPLATE = "tomato_load_template"

ROOT = Path(__file__).parents[1]
STATE = Path(__file__).parent / ".state"
_COMPOSE_FILE = Path(__file__).parent / "compose.yaml"
_SECRETS_FILE = STATE / "environment.json"
_PROCESSES_FILE = STATE / "processes.json"

_START_SECONDS = 20
_STOP_SECONDS = 15


# Explains a refusal without a traceback.
class LoadTestError(Exception):
    """A reason not to start or continue a load test."""


# Reads the random values of this environment.
def load_secrets() -> dict[str, str]:
    """Return the passwords, signing secrets and the marker of the environment.

    Raises:
        LoadTestError: If the environment was not created with ``up``.
    """
    if not _SECRETS_FILE.exists():
        raise LoadTestError("Start the environment first: python -m load_testing up")
    return json.loads(_SECRETS_FILE.read_text())


# Runs Docker Compose for our project only.
def _compose(*arguments: str) -> None:
    """Call Docker Compose with the project name and file of the load tests.

    Args:
        *arguments: Compose command, for example ``"up", "-d"``.
    """
    values = load_secrets()
    subprocess.run(
        ["docker", "compose", "-p", PROJECT, "-f", str(_COMPOSE_FILE), *arguments],
        check=True,
        env=os.environ
        | {
            "LOAD_POSTGRES_PASSWORD": values["postgres_password"],
            "LOAD_REDIS_PASSWORD": values["redis_password"],
        },
    )


# Starts the servers.
def start_containers() -> None:
    """Start PostgreSQL and Redis of the load tests, with new secrets the first time."""
    STATE.mkdir(exist_ok=True)
    if not _SECRETS_FILE.exists():
        names = ("postgres_password", "redis_password", "jwt", "webhook", "marker")
        # Only the owner may read the file, from the first moment on.
        with open(os.open(_SECRETS_FILE, os.O_CREAT | os.O_WRONLY, 0o600), "w") as file:
            json.dump({name: secrets.token_hex(24) for name in names}, file)
    _compose("up", "-d", "--wait")


# Names the prepared database of a version.
def _name_template(code: Path) -> str:
    """Return the name of the database that is copied for every run.

    An older version of the application does not understand newer tables. So another
    version, for a comparison, has a prepared database of its own.

    Args:
        code: Directory with the version.
    """
    return TEMPLATE if code == ROOT else f"{TEMPLATE}_compared"


# Creates everything that all test runs share.
async def start_environment(history_orders: int, code: Path = ROOT) -> None:
    """Start the containers and prepare a database full of finished orders.

    Args:
        history_orders: Number of finished orders. An almost empty database would
            make every query look fast.
        code: Directory with the version to prepare. That of the other one stays.
    """
    start_containers()
    template = _name_template(code)
    connection = await connect("postgres")
    try:
        await connection.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        await connection.execute(f"DROP DATABASE IF EXISTS {template} WITH (FORCE)")
        await connection.execute(f"CREATE DATABASE {template}")
    finally:
        await connection.close()
    migrate(template, code)
    connection = await connect(template)
    try:
        await create_history(connection, history_orders)
        await connection.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
    finally:
        await connection.close()


# Removes everything that belongs to the load tests.
def remove_environment() -> None:
    """Stop leftover processes and delete our containers and their volumes."""
    stop_leftover_processes()
    _compose("down", "--volumes")
    _SECRETS_FILE.unlink()


# Starts, stops, freezes or kills one container.
def control_container(action: str, service: str) -> None:
    """Run a Docker command on a container of the load tests.

    Args:
        action: ``start``, ``stop``, ``kill``, ``pause`` or ``unpause``.
        service: ``postgres`` or ``redis``.
    """
    subprocess.run(
        ["docker", action, f"{PROJECT}-{service}-1"],
        check=True,
        stdout=subprocess.DEVNULL,
    )


# Opens a direct connection for preparing and checking.
async def connect(database: str = DATABASE) -> asyncpg.Connection:
    """Connect to a database of the load tests.

    Args:
        database: Name of the database.
    """
    return await asyncpg.connect(
        host="127.0.0.1",
        port=POSTGRES_PORT,
        user="load",
        password=load_secrets()["postgres_password"],
        database=database,
        timeout=5,
    )


# Applies the migrations of this project.
def migrate(database: str, code: Path = ROOT) -> None:
    """Bring a database of the load tests to the latest schema.

    Args:
        database: Name of the database.
        code: Directory with the migrations.
    """
    settings = create_settings("load-migration", database=database)
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        cwd=code,
        env=make_process_environment(settings) | {"LOG_LEVEL": "WARNING"},
    )


# Gives a test run a fresh database.
async def reset_database(code: Path = ROOT) -> None:
    """Replace the working database with a copy of the prepared one.

    Args:
        code: Directory with the version of the application.

    Raises:
        LoadTestError: If no database was prepared for this version.
    """
    template = _name_template(code)
    connection = await connect("postgres")
    try:
        if not await connection.fetchval(
            "SELECT EXISTS (SELECT FROM pg_database WHERE datname = $1)", template
        ):
            raise LoadTestError("Prepare a database for this version first: up --code")
        migrate(template, code)
        await connection.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
        await connection.execute(f"CREATE DATABASE {DATABASE} TEMPLATE {template}")
        # Otherwise the write of the copied files would happen during the test.
        await connection.execute("CHECKPOINT")
    finally:
        await connection.close()


# Describes how the application is configured in a test.
def create_settings(
    key_prefix: str, *, database: str = DATABASE, **changes: Any
) -> Settings:
    """Return the application's default settings with our servers and secrets.

    ``.env`` is not read, so results do not depend on somebody's local values.

    Args:
        key_prefix: Start of all Redis keys. Each run uses a new one.
        database: Name of the database.
        **changes: Settings that differ from the defaults.
    """
    values = load_secrets()
    postgres = f"load:{values['postgres_password']}@127.0.0.1:{POSTGRES_PORT}"
    redis = f":{values['redis_password']}@127.0.0.1:{REDIS_PORT}/0"
    return Settings(
        _env_file=None,
        **{
            # The harness recognises its own API by this name.
            "app_name": f"Tomato Live load test {values['marker']}",
            "app_env": "test",
            "database_url": f"postgresql+asyncpg://{postgres}/{database}",
            "redis_url": f"redis://{redis}",
            "redis_key_prefix": key_prefix,
            "jwt_secret": values["jwt"],
            "payment_webhook_secret": values["webhook"],
            "eval_api_enabled": True,
        }
        | changes,
    )


# Hands the settings to another process.
def make_process_environment(settings: Settings) -> dict[str, str]:
    """Return environment variables that contain every setting.

    Environment variables take priority over ``.env``. Because every setting is
    included, nothing from ``.env`` can reach the processes.

    Args:
        settings: Settings of the test run.
    """
    values = {}
    for name, value in settings:
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        elif isinstance(value, tuple):
            # Lists are written as in .env, with commas.
            value = ",".join(str(item) for item in value)
        values[name.upper()] = str(value)
    return os.environ | values


# Lets only one load test run at a time.
@contextmanager
def only_one_test() -> Iterator[None]:
    """Hold a lock until the block ends.

    Two tests at once would falsify each other's results, and the second would replace
    the database of the first. The system releases the lock when a program ends, also
    after a crash.

    Raises:
        LoadTestError: If another load test is running.
    """
    STATE.mkdir(exist_ok=True)
    with (STATE / "lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LoadTestError("Another load test is running") from None
        yield


# Refuses every server that is not ours.
def check_target(base_url: str) -> None:
    """Make sure that a URL belongs to the API of the load tests.

    Args:
        base_url: Address the load would go to.

    Raises:
        LoadTestError: If the address is not on this computer, or if another
            program answers there. Nothing but a harmless GET was sent.
    """
    if urlsplit(base_url).hostname not in ("127.0.0.1", "localhost"):
        raise LoadTestError("Load is only sent to this computer (127.0.0.1)")
    with urllib.request.urlopen(f"{base_url}/openapi.json", timeout=5) as answer:
        title = json.load(answer)["info"]["title"]
    if load_secrets()["marker"] not in title:
        raise LoadTestError(f"{base_url} is not the API of the load tests")


# Runs the programs of the application.
class Services:
    """API, publisher and dispatch worker, each in a process of its own.

    Attributes:
        settings: Settings that all of them use.
        log_directory: Where their output goes, one file per program.
        processes: Running programs by name.
    """

    # Remembers how to start the programs.
    def __init__(
        self,
        settings: Settings,
        name: str,
        *,
        api_processes: int = 1,
        workers: int = 1,
        code: Path = ROOT,
        website_port: int | None = None,
    ) -> None:
        """Prepare the programs without starting them.

        Args:
            settings: Settings of the test run.
            name: Name of the run, used for the log directory.
            api_processes: Number of Uvicorn worker processes.
            workers: Number of dispatch workers.
            code: Directory with the ``app`` package to run.
            website_port: Serves the built website on this port, and passes requests
                for the API on. No website when omitted.
        """
        self.settings = settings
        self._code = code
        self.log_directory = STATE / "logs" / name
        self.log_directory.mkdir(parents=True, exist_ok=True)
        self.processes: dict[str, subprocess.Popen] = {}
        api = f"uvicorn app.main:app --host 127.0.0.1 --port {API_PORT}"
        api += " --timeout-graceful-shutdown 3"
        # As in production: only TRUSTED_PROXIES decides whose headers count. Without
        # this option, Uvicorn itself believes everybody who connects from this
        # computer.
        api += " --no-proxy-headers"
        if api_processes > 1:
            api += f" --workers {api_processes}"
        modules = {"api": api, "publisher": "app.workers.outbox_publisher"} | {
            f"worker-{number}": "app.workers.dispatch_worker"
            for number in range(1, workers + 1)
        }
        self._commands = {
            name: [sys.executable, "-m", *module.split()]
            for name, module in modules.items()
        }
        if website_port is not None:
            frontend = code / "frontend"
            self._commands["website"] = [
                str(frontend / "node_modules" / ".bin" / "vite"),
                "preview",
                str(frontend),
                "--host=127.0.0.1",
                f"--port={website_port}",
            ]

    # Lists the programs.
    @property
    def names(self) -> list[str]:
        """Return the names of all programs."""
        return list(self._commands)

    # Starts one program.
    def start(self, name: str) -> None:
        """Start a program and write down its process ID.

        Args:
            name: One of ``names``.
        """
        # Appending keeps the output of an earlier start in the same run.
        with open(self.log_directory / f"{name}.log", "a") as log:
            self.processes[name] = subprocess.Popen(
                self._commands[name],
                cwd=self._code,
                env=make_process_environment(self.settings)
                | {"BACKEND_URL": f"http://127.0.0.1:{API_PORT}"},
                stdout=log,
                stderr=subprocess.STDOUT,
                # Ctrl+C in the terminal must reach the harness only. It then stops
                # the programs in the right order.
                start_new_session=True,
            )
        self._save_process_ids()
        if name == "api":
            self._wait_for_api()

    # Ends one program.
    def stop(self, name: str, signal_number: int = signal.SIGTERM) -> int | None:
        """End a program and wait until it is gone.

        Args:
            name: One of ``names``.
            signal_number: SIGTERM asks politely, SIGKILL imitates a crash.

        Returns:
            Its exit code, or None if it was not running.
        """
        process = self.processes.pop(name, None)
        if process is None:
            return None
        process.send_signal(signal_number)
        try:
            code = process.wait(_STOP_SECONDS)
        except subprocess.TimeoutExpired:
            _kill_group(process.pid)
            code = process.wait(_STOP_SECONDS)
        self._save_process_ids()
        return code

    # Runs all programs for a while.
    @contextmanager
    def running(self) -> Iterator["Services"]:
        """Start everything, and stop everything whatever happens."""
        # Fails with a clear message if something else uses the port.
        if _answers(API_PORT):
            raise LoadTestError(f"Port {API_PORT} is in use")
        try:
            for name in self._commands:
                self.start(name)
            check_target(f"http://127.0.0.1:{API_PORT}")
            yield self
        finally:
            # The API first: it ends its streams while the others still work.
            for name in list(self.processes):
                self.stop(name)

    # Waits until requests are answered.
    def _wait_for_api(self) -> None:
        """Return as soon as the API answers.

        Raises:
            LoadTestError: If it ends or stays silent. Its log says why.
        """
        give_up_at = time.monotonic() + _START_SECONDS
        while time.monotonic() < give_up_at:
            if self.processes["api"].poll() is not None:
                break
            if _answers(API_PORT):
                return
            time.sleep(0.05)
        raise LoadTestError(f"The API did not start, see {self.log_directory}/api.log")

    # Remembers what must be stopped if the harness itself is killed.
    def _save_process_ids(self) -> None:
        """Write the IDs and start times of the running programs to a file."""
        processes = {
            name: [process.pid, _get_start_time(process.pid)]
            for name, process in self.processes.items()
        }
        _PROCESSES_FILE.write_text(json.dumps(processes))


# Identifies a process together with its ID.
def _get_start_time(process_id: int) -> str:
    """Return when a process was started, or an empty text if it does not exist.

    Args:
        process_id: ID of the process.
    """
    return subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(process_id)],
        capture_output=True,
        text=True,
        # "ps" reports an error if the process is gone. That is an answer as well.
        check=False,
    ).stdout.strip()


# Asks the API for a sign of life.
def _answers(port: int) -> bool:
    """Return whether something answers HTTP requests on a local port.

    Args:
        port: Port on 127.0.0.1.
    """
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health/live", timeout=1):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


# Ends a program that does not react.
def _kill_group(process_id: int) -> None:
    """Kill a program together with its child processes.

    Args:
        process_id: ID of a process that was started with a session of its own.
    """
    try:
        os.killpg(process_id, signal.SIGKILL)
    except ProcessLookupError:
        pass


# Cleans up after a harness that was killed.
def stop_leftover_processes() -> list[str]:
    """Stop programs of an earlier run that are still there.

    The system gives the ID of a finished process to another program later. So a
    process is stopped only if its start time is the one we wrote down.

    Returns:
        Names of the stopped programs.
    """
    if not _PROCESSES_FILE.exists():
        return []
    processes: Mapping[str, tuple[int, str]] = json.loads(_PROCESSES_FILE.read_text())
    stopped = []
    for name, (process_id, start_time) in processes.items():
        if start_time and _get_start_time(process_id) == start_time:
            _kill_group(process_id)
            stopped.append(name)
    _PROCESSES_FILE.unlink()
    return stopped
