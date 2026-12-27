"""Turns results into tables."""

from typing import Any


# Builds a Markdown table.
def make_table(header: list[str], rows: list[list[Any]]) -> str:
    """Return a Markdown table with aligned columns.

    Args:
        header: Column names.
        rows: Cells. None is shown as a dash.
    """
    cells = [header] + [["–" if c is None else str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]
    lines = [
        "| " + " | ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)) + " |"
        for row in cells
    ]
    lines.insert(1, "|" + "|".join("-" * (width + 2) for width in widths) + "|")
    return "\n".join(lines)


# Shows durations in one row.
def _duration_cells(values: dict[str, Any]) -> list[Any]:
    """Return mean, percentiles and maximum.

    Args:
        values: Summary of a histogram.
    """
    return [values[name] for name in ("mean", "p50", "p95", "p99", "max")]


# Shows the requests of one stage.
def make_request_table(requests: dict[str, Any]) -> str:
    """Return a table with one row per kind of request.

    Args:
        requests: Part ``requests`` of a stage.
    """
    return make_table(
        [
            "request",
            "sent",
            "ok",
            "403/409",
            "failed",
            "per_s",
            "mean",
            "p50",
            "p95",
            "p99",
            "max",
        ],
        [
            [
                name,
                values["attempted"],
                values["succeeded"],
                values["expected_rejections"],
                values["unexpected_failures"],
                values["per_second"],
                *_duration_cells(values["milliseconds"]),
            ]
            for name, values in requests.items()
        ],
    )


# Shows durations that are not requests.
def make_duration_table(durations: dict[str, Any]) -> str:
    """Return a table with one row per duration.

    Args:
        durations: Summaries by name.
    """
    return make_table(
        ["milliseconds", "count", "mean", "p50", "p95", "p99", "max"],
        [
            [name, values["count"], *_duration_cells(values)]
            for name, values in durations.items()
        ],
    )


# Prints what matters after a run.
def print_summary(result: dict[str, Any]) -> None:
    """Print the tables of a profile.

    Args:
        result: Result of ``run_profile``.
    """
    for name, stage in result["stages"].items():
        print(f"\n### {name}\n")
        print(
            make_table(
                ["throughput", "per second"],
                [[key, value] for key, value in stage["throughput"].items()],
            )
        )
        print("\n" + make_request_table(stage["clients"]["requests"]))
        durations = stage["clients"]["durations"] | stage["dispatch"]
        print("\n" + make_duration_table(durations))
        print(
            "\n"
            + make_table(
                ["resource", "mean", "max"],
                [
                    [key, value["mean"], value["max"]]
                    for key, value in stage["resources"].items()
                ],
            )
        )
        print("\nCounts:", stage["clients"]["counts"])
    print("\nDrain:", result["drain"], " Stopped because:", result["stopped_because"])
    print("Orders:", result["orders"])
    print("Correctness:", result["correctness"])
    print("Logs:", result["logs"])


# Prints a result that is not a profile.
def print_result(result: dict[str, Any], indent: str = "") -> None:
    """Print nested values, and tables for requests.

    Args:
        result: Result of one of the special tests.
        indent: Start of each line.
    """
    for name, value in result.items():
        is_requests = isinstance(value, dict) and all(
            isinstance(item, dict) and "milliseconds" in item for item in value.values()
        )
        if is_requests and value:
            print(f"\n{indent}{name}\n{make_request_table(value)}\n")
        elif isinstance(value, dict) and value:
            print(f"{indent}{name}:")
            print_result(value, indent + "  ")
        else:
            print(f"{indent}{name}: {value}")
