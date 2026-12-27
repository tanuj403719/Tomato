"""Copies the most important load test results into the website.

    uv run python -m load_testing.website

The website must not invent anything, and it must not show a result that is not in the
report. So nobody types numbers there by hand: this program copies them, and a test
compares the copy with the source.
"""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from load_testing.environment import ROOT

SOURCE = Path("reports/final_benchmark_results.json")
REPORT = Path("reports/final_performance_report.md")
TARGET = Path("frontend/src/features/operations/benchmarks.json")

# What describes the computer of a test. In low power mode, it is about a third slower.
_MACHINE = ("processor", "cores", "memory_gib", "system", "python", "low_power_mode")

# The same for the failure tests, which the page of the demo scenarios explains.
FAILURES_REPORT = Path("reports/final_test_report.md")
FAILURES_TARGET = Path("frontend/src/features/scenarios/reliability.json")

# The results to show: name in the source -> short title.
_RUNS = {
    "expected": "1 order per second: more than an average day",
    "peak": "3 orders per second: 5 times the average",
    "peak, 10 viewers": "The same, while 10 people watch the control center",
    "higher peak": "6 orders per second: 10 times the average",
    "higher peak, 2 API processes": "The same with 2 API processes",
    "soak": "10 minutes without a break",
    "stress": "Until something gives way",
}
# Durations of dispatch to show: name in the source -> key on the website.
_DISPATCH = {
    "READY to published in Redis": "ready_to_published",
    "READY to first offer": "ready_to_first_offer",
    "READY to assignment (includes thinking)": "ready_to_assigned",
}

# The failures to show: name in the source -> key on the website. The first two happened
# while people used the system, and the others at an exact point of the work.
_OUTAGES = {"Redis killed": "redis_killed", "PostgreSQL killed": "postgres_killed"}
_CRASHES = {
    "Publisher killed before XADD": "publisher_before_sending",
    "Publisher killed after XADD": "publisher_after_sending",
    "Worker killed before XACK": "worker_before_confirming",
    "Worker killed during a search": "worker_during_search",
    "Redis lost the message": "message_lost",
}


# Describes the computer.
def _describe_machine(runs: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Return the computer on which all the tests ran.

    Args:
        runs: Results from the source.

    Raises:
        ValueError: If the tests ran on different computers. One description would then
            be wrong for some of them.
    """
    machines = [{name: run["machine"][name] for name in _MACHINE} for run in runs]
    if any(machine != machines[0] for machine in machines):
        raise ValueError("The selected tests ran on different computers")
    return machines[0]


# Copies the statistics of a duration.
def _copy_statistics(values: Mapping[str, Any]) -> dict[str, Any]:
    """Return the number of measurements and the percentiles, in milliseconds.

    Args:
        values: Statistics from the source.
    """
    return {name: values[name] for name in ("count", "p50", "p95", "p99")}


# Copies one step of a test.
def _copy_step(name: str, step: Mapping[str, Any]) -> dict[str, Any]:
    """Return load, throughput, failures and latencies of a step.

    Args:
        name: Name of the step.
        step: Measurements from the source.
    """
    load, throughput = step["load"], step["throughput"]
    requests = step["clients"]["requests"]

    # Adds up a value of all endpoints.
    def total(field: str) -> int:
        """Return the sum over all endpoints.

        Args:
            field: Name of the value.
        """
        return sum(values[field] for values in requests.values())

    return {
        "name": name,
        "seconds": load["seconds"],
        "riders": load["riders"],
        "streams": load["streams"],
        "orders_per_second": {
            "planned": throughput["orders_planned_per_second"],
            "created": throughput["orders_created_per_second"],
        },
        "locations_per_second": {
            "planned": throughput["locations_planned_per_second"],
            "stored": throughput["locations_stored_per_second"],
        },
        "requests": {
            "attempted": total("attempted"),
            # Requests that had to be refused, such as those of strangers.
            "refused_on_purpose": total("expected_rejections"),
            "failed": total("unexpected_failures") + total("timeouts"),
        },
        "endpoints": {
            endpoint: _copy_statistics(values["milliseconds"])
            for endpoint, values in requests.items()
        },
    }


# Copies one test.
def _copy_run(name: str, title: str, run: Mapping[str, Any]) -> dict[str, Any]:
    """Return a test with all its steps.

    Args:
        name: Name in the source.
        title: Title for the website.
        run: Result from the source.
    """
    options, correctness = run["options"], run["correctness"]
    return {
        "id": name,
        "title": title,
        "started_at": run["started_at"],
        "api_processes": options["api_processes"],
        "dispatch_workers": options["dispatch_workers"],
        "offers_at_once": options["changed_settings"]["dispatch_offer_batch_size"],
        # Why the test ended early. Empty if it reached its end.
        "stopped_because": run["stopped_because"],
        "rule_violations": sum(
            sum(correctness[part].values())
            for part in (
                "violations_during_the_test",
                "violations_at_the_end",
                "violations_seen_by_clients",
            )
        ),
        "steps": [_copy_step(step, values) for step, values in run["stages"].items()],
        "dispatch": {
            key: _copy_statistics(run["dispatch_overall"][label])
            for label, key in _DISPATCH.items()
        },
    }


# Builds the extract.
def create_extract(results: Mapping[str, Any]) -> dict[str, Any]:
    """Select what the website shows.

    Args:
        results: Content of the file with all results.

    Raises:
        ValueError: If the tests ran on different computers.
    """
    return {
        "source": str(SOURCE),
        "report": str(REPORT),
        "machine": _describe_machine([results[name] for name in _RUNS]),
        "runs": [
            _copy_run(name, title, results[name]) for name, title in _RUNS.items()
        ],
    }


# Builds the extract of the failure tests.
def create_failure_extract(results: Mapping[str, Any]) -> dict[str, Any]:
    """Select what the website says about failures.

    Args:
        results: Content of the file with all results.

    Raises:
        ValueError: If the tests ran on different computers.
    """
    outages, crashes = results["outages"], results["crashes"]
    return {
        "source": str(SOURCE),
        "report": str(FAILURES_REPORT),
        "machine": _describe_machine([outages, crashes]),
        "outages": {
            "tested_at": outages["started_at"],
            "results": {
                key: {
                    "outage_seconds": test["outage_seconds"],
                    "seconds_until_healthy": test["seconds_until_healthy"],
                    "seconds_until_no_backlog": test["seconds_until_no_backlog"],
                    "orders": test["requests_during_the_outage"]["POST /api/orders"],
                    "rule_violations": sum(test["violations"].values()),
                }
                for key, test in (
                    (key, outages["scenarios"][name]) for name, key in _OUTAGES.items()
                )
            },
        },
        "crashes": {
            "tested_at": crashes["started_at"],
            # How long a program keeps its work to itself. A crash is noticed after
            # that.
            "lease_seconds": crashes["settings"]["dispatch_claim_lease_seconds"],
            "reconcile_seconds": crashes["settings"][
                "dispatch_reconcile_grace_seconds"
            ],
            "results": {
                key: {
                    "seconds_until_recovered": test["seconds_until_recovered"],
                    "messages_in_redis": test["messages_in_redis"],
                    "dispatch_jobs": test["dispatch_jobs"],
                    "is_delivered": test["is_delivered"],
                    "rule_violations": sum(test["violations"].values()),
                }
                for key, test in (
                    (key, crashes["scenarios"][name]) for name, key in _CRASHES.items()
                )
            },
        },
    }


# Creates the text of a file.
def _render(extract: dict[str, Any]) -> str:
    """Return an extract as JSON.

    Args:
        extract: What the website shows.
    """
    return json.dumps(extract, indent=2, ensure_ascii=False) + "\n"


# Creates the text of the file with the load tests.
def render_extract() -> str:
    """Read all load tests and return the extract as JSON."""
    return _render(create_extract(json.loads((ROOT / SOURCE).read_text())))


# Creates the text of the file with the failure tests.
def render_failure_extract() -> str:
    """Read all failure tests and return the extract as JSON."""
    results = json.loads((ROOT / SOURCE).read_text())
    return _render(create_failure_extract(results))


if __name__ == "__main__":
    (ROOT / TARGET).write_text(render_extract())
    (ROOT / FAILURES_TARGET).write_text(render_failure_extract())
    print(f"Written: {TARGET}, {FAILURES_TARGET}")
