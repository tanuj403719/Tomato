"""Load tests for an isolated copy of Tomato Live on this computer.

    uv run python -m load_testing up                          # create the environment
    uv run python -m load_testing run smoke --env isolated    # run a profile
    uv run python -m load_testing down                        # remove everything

Nothing here uses ``.env`` or the development containers.
"""

import argparse
import json
import platform
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import uvloop

from load_testing.endpoints import run_endpoints
from load_testing.environment import (
    API_PORT,
    ROOT,
    LoadTestError,
    only_one_test,
    remove_environment,
    start_environment,
    stop_leftover_processes,
)
from load_testing.failures import run_crashes, run_outages
from load_testing.profiles import PROFILES
from load_testing.queries import run_queries
from load_testing.races import run_races
from load_testing.report import print_result, print_summary
from load_testing.runner import Options, run_profile
from load_testing.stack import (
    WEBSITE_PORT,
    create_stack_settings,
    prepare_stack,
    run_stack,
)

# Ignored by Git. So a quick try never replaces a result that a report is about.
DEFAULT_OUTPUT = Path("load_testing/.state/results.json")


# Limits a number on the command line.
def _between(lowest: float, highest: float, kind: type = float) -> Callable:
    """Return a converter for argparse that refuses values out of range.

    Args:
        lowest: Smallest accepted value.
        highest: Largest accepted value.
        kind: ``int`` or ``float``.
    """

    # Converts and checks one value.
    def convert(text: str) -> float:
        """Return the number.

        Args:
            text: Text from the command line.
        """
        value = kind(text)
        if not lowest <= value <= highest:
            raise argparse.ArgumentTypeError(f"must be from {lowest} to {highest}")
        return value

    return convert


# Reads NAME=VALUE.
def _parse_setting(text: str) -> tuple[str, str]:
    """Return the name of an application setting in lower case, and its value.

    Args:
        text: For example ``DB_POOL_SIZE=20``.
    """
    name, separator, value = text.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError("must look like NAME=VALUE")
    return name.lower(), value


# Checks a directory with another version.
def _find_code(text: str) -> Path:
    """Return a directory that contains the application.

    Args:
        text: Path from the command line.
    """
    path = Path(text).resolve()
    if not (path / "app" / "main.py").exists():
        raise argparse.ArgumentTypeError("contains no app/main.py")
    return path


# Defines the command line.
def parse_arguments() -> argparse.Namespace:
    """Read the command and its options."""
    parser = argparse.ArgumentParser(
        prog="python -m load_testing", description="Load tests on this computer"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    up = commands.add_parser("up", help="create the isolated environment")
    up.add_argument(
        "--history",
        type=_between(0, 1_000_000, int),
        default=50_000,
        help="finished orders in the database (default: 50000, one day)",
    )
    up.add_argument(
        "--code",
        type=_find_code,
        default=ROOT,
        metavar="DIRECTORY",
        help="prepare a database for another version, to compare the two",
    )
    commands.add_parser("down", help="remove the environment with all its data")

    # Options that every test understands.
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--env",
        required=True,
        choices=["isolated"],
        help="confirms that the isolated environment is the target",
    )
    shared.add_argument("--label", help="name of the result (default: the profile)")
    shared.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        metavar="FILE",
        help=f"JSON file that gets the result (default: {DEFAULT_OUTPUT})",
    )
    shared.add_argument("--seed", type=int, default=1)
    shared.add_argument("--base-url", default=f"http://127.0.0.1:{API_PORT}")
    shared.add_argument("--max-in-flight", type=_between(1, 5000, int), default=500)
    shared.add_argument("--api-processes", type=_between(1, 8, int), default=1)
    shared.add_argument("--workers", type=_between(1, 8, int), default=1)
    shared.add_argument(
        "--parallel-offers",
        type=_between(1, 20, int),
        default=1,
        help="riders who are asked at the same time (default: 1, sequential)",
    )
    shared.add_argument(
        "--code",
        type=_find_code,
        default=ROOT,
        metavar="DIRECTORY",
        help="run the application in another directory, to compare two versions",
    )
    shared.add_argument(
        "--setting",
        type=_parse_setting,
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="change an application setting, for example DB_POOL_SIZE=20",
    )

    run = commands.add_parser("run", parents=[shared], help="run a profile")
    run.add_argument("profile", choices=PROFILES)
    run.add_argument("--duration", type=_between(5, 86400), help="seconds, all stages")
    run.add_argument("--warm-up", type=_between(0, 600), help="seconds")
    run.add_argument("--order-rate", type=_between(0, 100), help="peak orders/second")
    run.add_argument("--riders", type=_between(1, 10_000, int))
    run.add_argument("--restaurants", type=_between(6, 10_000, int))
    run.add_argument("--customers", type=_between(6, 10_000, int))
    run.add_argument("--streams", type=_between(0, 5000, int))
    run.add_argument("--allow-overload", action="store_true")
    run.add_argument(
        "--viewers",
        type=_between(0, 200, int),
        default=0,
        help="people who look at the control center, each in a demo of their own",
    )
    commands.add_parser(
        "endpoints", parents=[shared], help="measure each endpoint alone"
    )
    races = commands.add_parser(
        "races", parents=[shared], help="let riders compete beside normal traffic"
    )
    races.add_argument("--duration", type=_between(5, 3600), default=30)
    commands.add_parser(
        "queries", parents=[shared], help="explain the most important queries"
    )
    commands.add_parser(
        "outages", parents=[shared], help="interrupt servers beside normal traffic"
    )
    commands.add_parser(
        "crashes", parents=[shared], help="kill the workers at exact points"
    )
    stack = commands.add_parser(
        "stack", parents=[shared], help="run everything with the website, for a browser"
    )
    stack.add_argument(
        "--access-code",
        required=True,
        help="code that starts a demo there, at least 16 characters",
    )
    stack.add_argument(
        "--website-port",
        type=_between(1024, 65535, int),
        default=WEBSITE_PORT,
        help=f"port of the website (default: {WEBSITE_PORT})",
    )
    return parser.parse_args()


# Collects the options of a run.
def make_options(arguments: argparse.Namespace) -> Options:
    """Turn the command line into options.

    Args:
        arguments: Parsed arguments of a test command.
    """
    return Options(
        base_url=arguments.base_url,
        seed=arguments.seed,
        max_in_flight=arguments.max_in_flight,
        api_processes=arguments.api_processes,
        workers=arguments.workers,
        settings={"dispatch_offer_batch_size": arguments.parallel_offers}
        | dict(arguments.setting),
        # Only profiles can have viewers.
        viewers=getattr(arguments, "viewers", 0),
        code=arguments.code,
    )


# Describes the computer.
def describe_machine() -> dict[str, str]:
    """Return hardware and software versions for the report."""

    # Runs a command.
    def ask(*command: str) -> str:
        """Return the output of a command, or an empty text.

        Args:
            *command: Program and arguments.
        """
        # A missing answer only leaves a gap in the report, so errors are not raised.
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        return result.stdout.strip()

    settings = ask("pmset", "-g")
    return {
        "processor": ask("sysctl", "-n", "machdep.cpu.brand_string"),
        "cores": ask("sysctl", "-n", "hw.ncpu"),
        "memory_gib": str(int(ask("sysctl", "-n", "hw.memsize") or 0) // 2**30),
        "system": f"macOS {platform.mac_ver()[0]}",
        "python": platform.python_version(),
        "docker": ask("docker", "version", "--format", "{{.Server.Version}}"),
        "docker_limits": ask(
            "docker", "info", "--format", "{{.NCPU}} CPUs, {{.MemTotal}} bytes"
        ),
        "power": ask("pmset", "-g", "batt").splitlines()[0],
        # In this mode, the processor is about a third slower.
        "low_power_mode": "on" if "lowpowermode         1" in settings else "off",
        "load_before": ask("sysctl", "-n", "vm.loadavg"),
        "swap_before": ask("sysctl", "-n", "vm.swapusage"),
    }


# Adds a result to the file.
def save_result(path: Path, label: str, result: dict[str, Any]) -> None:
    """Write a result under its label and keep all others.

    Args:
        path: JSON file.
        label: Name of the result. An older one with the same name is replaced.
        result: What was measured.
    """
    results = json.loads(path.read_text()) if path.exists() else {}
    results[label] = result
    path.parent.mkdir(parents=True, exist_ok=True)
    # Writing a new file first keeps the old one if something goes wrong.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    temporary.replace(path)
    print(f"Saved as {label!r} in {path}")


# Runs the chosen command.
def execute(arguments: argparse.Namespace) -> None:
    """Do what the command line asks for.

    Args:
        arguments: Result of ``parse_arguments``.
    """
    if arguments.command == "up":
        uvloop.run(start_environment(arguments.history, arguments.code))
        print("Ready")
        return
    if arguments.command == "down":
        remove_environment()
        print("Removed")
        return

    if stopped := stop_leftover_processes():
        print(f"Stopped leftovers of an interrupted run: {', '.join(stopped)}")
    if arguments.command == "stack":
        uvloop.run(prepare_stack())
        run_stack(
            create_stack_settings(arguments.access_code, **dict(arguments.setting)),
            arguments.website_port,
        )
        return
    machine = describe_machine()
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    options = make_options(arguments)
    if arguments.command != "run":
        print(arguments.command)
        result = uvloop.run(
            {
                "endpoints": lambda: run_endpoints(options),
                "races": lambda: run_races(options, arguments.duration),
                "outages": lambda: run_outages(options),
                "crashes": lambda: run_crashes(options),
                "queries": lambda: run_queries(options),
            }[arguments.command]()
        )
        print_result(result)
        label = arguments.label or arguments.command
        details = {"machine": machine, "started_at": started_at}
        save_result(arguments.output, label, details | result)
        return

    profile = PROFILES[arguments.profile].adjusted(
        seconds=arguments.duration,
        orders_per_second=arguments.order_rate,
        riders=arguments.riders,
        streams=arguments.streams,
    )
    changes = {
        "warm_up_seconds": arguments.warm_up,
        "restaurants": arguments.restaurants,
        "customers": arguments.customers,
        "allow_overload": arguments.allow_overload or None,
    }
    profile = profile.replace(
        **{name: value for name, value in changes.items() if value is not None}
    )
    print(f"{arguments.profile}: {profile.description}")
    result = uvloop.run(run_profile(arguments.profile, profile, options))
    print_summary(result)
    label = arguments.label or arguments.profile
    save_result(arguments.output, label, {"machine": machine} | result)


if __name__ == "__main__":
    try:
        chosen = parse_arguments()
        with only_one_test():
            execute(chosen)
    except LoadTestError as error:
        sys.exit(str(error))
